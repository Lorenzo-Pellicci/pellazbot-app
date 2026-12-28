"""Cali di prezzo nelle ricerche di Amazon.it, senza abbonamenti e senza il tuo account.

Legge i risultati di ogni ricerca (circa 300 articoli l'una), ricorda i prezzi e segnala chi scende molto sotto il proprio
prezzo abituale. Segnala soltanto: prima di comprare il motore riapre la pagina dell'articolo e ricontrolla tutto.
"""
from __future__ import annotations

import json
import os
import queue
import re
import statistics
import threading
import time
from pathlib import Path
from urllib.parse import quote_plus

from playwright.sync_api import Error as PWError, sync_playwright

import keepa

MAX_RICERCHE = 10
PAGINE = 7                # Amazon non ne mostra di più: circa 300 articoli
PAUSA = 2.0               # secondi tra due pagine
RIPASSO = 3600            # secondi tra due letture complete della stessa ricerca
IMPARA = 86400            # secondi di osservazione prima di fidarsi del prezzo abituale
MEMORIA = 90 * 86400      # prezzi più vecchi di così non contano
TRATTI = 60               # cambi di prezzo ricordati per ogni articolo
PER_GIRO = 5              # articoli da verificare su Amazon a ogni giro, i più scontati
MIN_SIMILI = 15           # con meno articoli simili il prezzo di mezzo non dice niente
SCADENZA = 300            # secondi dopo i quali una segnalazione è vecchia

STATO = {"ultimo": 0.0, "durata_giro": 0, "conosciuti": 0, "pronti": 0, "errore": ""}

LEGGI = """() => ({
  ultima: Math.max(1, ...[...document.querySelectorAll('.s-pagination-item')].map(x => parseInt(x.textContent) || 0)),
  riconosciuta: !!document.querySelector('.s-main-slot, .s-no-outline, [data-component-type=s-search-results]'),
  articoli: [...document.querySelectorAll('[data-component-type=s-search-result][data-asin]')].map(x => {
    const p = x.querySelector('.a-price:not(.a-text-price) .a-offscreen'), f = x.querySelector('img.s-image'), m = (x.innerText || '').match(/Mediano:?\\s*([\\d.,\\s]+€)/);
    return {asin: x.dataset.asin, nome: [...x.querySelectorAll('h2')].map(h => h.textContent.trim()).join(' '), prezzo: p ? p.textContent : '', mediano: m ? m[1] : '', foto: f ? f.src : ''};
  }).filter(x => /^[A-Z0-9]{10}$/.test(x.asin))})"""


def testi(scritto: str) -> list[str]:
    """Una ricerca per riga, senza doppioni."""
    righe = list(dict.fromkeys(" ".join(r.split())[:100] for r in str(scritto).splitlines() if r.strip()))
    if len(righe) > MAX_RICERCHE:
        raise ValueError(f"Al massimo {MAX_RICERCHE} ricerche.")
    return righe


def _piatto(testo: str) -> str:
    return re.sub(r"(\d)\s+(gb|tb|mb|mhz|w|kg|g|ml|l|cm|mm)\b", r"\1\2", testo.lower())


def simile(testo: str, nome: str) -> bool:
    """Il titolo ha tutte le parole con un numero («ddr5», «32gb») e più di metà del totale; senza numeri servono tutte."""
    parole, titolo = _piatto(testo).split(), _piatto(nome)
    ci_sono = [p for p in parole if keepa._contiene(titolo, p)]
    precise = [p for p in parole if any(c.isdigit() for c in p)]
    return all(p in ci_sono for p in precise or parole) and len(ci_sono) > len(parole) / 2


def abituale(storia: list, ora: float) -> tuple[float, float]:
    """(prezzo a cui l'articolo è rimasto per più tempo, secondi di osservazione). `storia` = [[da quando, prezzo], ...]."""
    tratti = []
    for i, (da, prezzo) in enumerate(storia):
        fine = storia[i + 1][0] if i + 1 < len(storia) else ora
        durata = fine - max(da, ora - MEMORIA)
        if durata > 0 or len(storia) == 1:
            tratti.append((prezzo, max(durata, 0.0)))
    totale, somma = sum(d for _, d in tratti), 0.0
    for prezzo, durata in sorted(tratti):  # mediana pesata sul tempo: un calo appena arrivato non la sposta
        somma += durata
        if somma >= totale / 2:
            return prezzo, totale
    return 0.0, 0.0


class Prezzi:
    """La memoria dei prezzi, in dati/prezzi.json. Se si rovina si riparte: non contiene ordini."""

    def __init__(self, file: Path):
        self.file, self.salvata = file, time.time()
        try:
            d = json.loads(file.read_text(encoding="utf-8"))
            self.d = {x: v for x, v in d.items() if v["g"] and all(len(t) == 2 for t in v["g"])}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.d = {}

    def nota(self, asin: str, prezzo: float, ora: float) -> None:
        v = self.d.setdefault(asin, {"g": [], "u": ora})
        if not v["g"] or v["g"][-1][1] != prezzo:
            v["g"] = (v["g"] + [[round(ora), prezzo]])[-TRATTI:]
        v["u"] = round(ora)

    def salva(self) -> None:
        ora = time.time()
        self.d = {x: v for x, v in self.d.items() if ora - v["u"] < MEMORIA}
        self.file.parent.mkdir(exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.file)
        self.salvata = ora


class Ricerche:
    """Gira in secondo piano con un browser suo; il motore prende gli articoli da verificare con `prossimo()`."""

    def __init__(self, conf, esclusi, registra, *, base, file, prezzo, blocco, ogni):
        self.conf, self.esclusi, self.registra = conf, esclusi, registra
        self.base, self.prezzo, self.blocco, self.ogni = base, prezzo, blocco, ogni
        self.coda: queue.Queue = queue.Queue()
        self.in_coda: set[str] = set()
        self.fine = threading.Event()
        self.prezzi = Prezzi(file)
        self.gruppi: dict[str, set[str]] = {}   # articoli incontrati in ogni ricerca
        self.complete: dict[str, float] = {}
        self.simili: dict[str, set[str]] = {}   # per ogni ricerca, gli articoli che corrispondono davvero alle parole
        STATO.update(errore="", ultimo=0.0, durata_giro=0)
        self.filo = threading.Thread(target=self._lavora, daemon=True)
        self.filo.start()

    def accesa(self) -> bool:
        k = self.conf()
        return bool(k["cerca_acceso"] and k["cerca"])

    def metti(self, p: dict) -> None:
        self.in_coda.add(p["asin"])
        self.coda.put((time.time(), p))

    def prossimo(self) -> dict | None:
        while True:
            try:
                quando, p = self.coda.get_nowait()
            except queue.Empty:
                return None
            self.in_coda.discard(p["asin"])
            if self.accesa() and time.time() - quando < SCADENZA:
                return p

    def filtro(self, testo: str, k: dict) -> str:
        """La lettura completa chiede solo la fascia di prezzo scelta; le altre solo gli articoli scesi abbastanza da interessare."""
        noti = [abituale(self.prezzi.d[x]["g"], time.time())[0] for x in self.gruppi.get(testo, ()) if x in self.prezzi.d]
        if not noti or time.time() - self.complete.get(testo, 0) > RIPASSO:
            return (f"&low-price={int(k['valore_min'])}" if k["valore_min"] >= 1 else "") + (f"&high-price={int(k['valore_max']) + 1}" if k["valore_max"] else "")
        alto = min(k["massimo"], min(max(noti), k["valore_max"] or max(noti)) * (1 - k["sconto"] / 100))
        basso = k["valore_min"] * (1 - k["sconto"] / 100) / 4  # sotto ci sono solo accessori
        return f"&low-price={max(1, int(basso))}&high-price={int(alto) + 1}"

    def di_mezzo(self, testo: str) -> tuple[float, int]:
        """(prezzo di mezzo degli articoli simili, quanti sono). Zero se sono troppo pochi."""
        v = [self.prezzi.d[x]["g"][-1][1] for x in self.simili.get(testo, ()) if x in self.prezzi.d]
        return (statistics.median(v), len(v)) if len(v) >= MIN_SIMILI else (0.0, len(v))

    def leggi(self, page, testo: str, k: dict) -> list[dict]:
        """Legge una ricerca, aggiorna la memoria e restituisce gli articoli da verificare, dal più scontato."""
        completa = time.time() - self.complete.get(testo, 0) > RIPASSO
        filtro, trovati, pagina, ultima = self.filtro(testo, k), {}, 1, 1
        while pagina <= min(ultima, PAGINE):
            if pagina > 1 and self.fine.wait(PAUSA):
                return []
            r = page.goto(f"{self.base()}/s?k={quote_plus(testo)}{filtro}&page={pagina}", wait_until="domcontentloaded", timeout=45000)
            if self.blocco(page):
                raise RuntimeError("Amazon chiede una verifica: rallento le ricerche")
            if r and r.status >= 400:
                raise RuntimeError(f"Amazon risponde alle ricerche con errore {r.status}")
            d = page.evaluate(LEGGI)
            if not d["articoli"]:
                if not d["riconosciuta"]:
                    raise RuntimeError("Non riconosco la pagina delle ricerche di Amazon")
                break
            for x in d["articoli"]:
                trovati.setdefault(x["asin"], x)
            ultima, pagina = max(ultima, d["ultima"]), pagina + 1
        ora, candidati, esclusi = time.time(), [], self.esclusi() | self.in_coda
        costi = {asin: v for asin, x in trovati.items() if (v := self.prezzo(x["prezzo"]))}
        for asin, v in costi.items():
            self.prezzi.nota(asin, v, ora)
        if completa:  # le altre letture vedono solo i prezzi bassi: falserebbero il prezzo di mezzo
            self.simili[testo] = {asin for asin in costi if simile(testo, trovati[asin]["nome"])}
        mezzo, quanti = self.di_mezzo(testo)
        for asin, v in costi.items():
            x = trovati[asin]
            media, visto_da = abituale(self.prezzi.d[asin]["g"], ora)
            mediano = self.prezzo(x["mediano"])  # quello che dichiara Amazon, quando c'è
            if mediano:
                media = min(media, mediano) if visto_da >= IMPARA else mediano
            tetto = keepa.adatto(k, asin, x["nome"], v, media, esclusi, ora)
            da_poco, confronto = not mediano and visto_da < IMPARA, 0
            if da_poco and k["simili"] != "no" and mezzo and simile(testo, x["nome"]):  # non so ancora quanto costa di solito: guardo gli altri
                if alto := keepa.adatto(k, asin, x["nome"], v, mezzo, esclusi, ora):
                    tetto, media, da_poco, confronto = alto, mezzo, False, quanti
            if tetto:
                candidati.append({"asin": asin, "nome": x["nome"][:120] or asin, "foto": "", "prezzo_max": tetto, "quantita": 1, "spedizione_max": k["spedizione"],
                                  "venditori": k["venditori"], "stato": "attivo", "nota": "", "di_passaggio": True,
                                  "keepa": {"prezzo": v, "media": media, "famiglia": asin, "fonte": "ricerche", "da_poco": da_poco, "simili": confronto}})
        self.gruppi.setdefault(testo, set()).update(x for x in trovati if x in self.prezzi.d)
        if completa:
            self.complete[testo] = ora
        return sorted(candidati, key=lambda p: p["keepa"]["prezzo"] / p["keepa"]["media"])[:PER_GIRO]

    def conta(self) -> None:
        ora = time.time()
        STATO.update(conosciuti=len(self.prezzi.d), pronti=sum(abituale(v["g"], ora)[1] >= IMPARA for v in self.prezzi.d.values()))

    def _giro(self, page) -> None:
        inizio, k = time.time(), self.conf()
        for testo in k["cerca"]:
            if self.fine.is_set() or not self.accesa():
                return
            buoni = self.leggi(page, testo, self.conf())
            if self.fine.is_set():
                return
            if buoni:
                self.registra(f"Ricerca «{testo}»: {len(buoni)} " + ("calo di prezzo, lo verifico." if len(buoni) == 1 else "cali di prezzo, li verifico."))
            for p in buoni:
                self.metti(p)
            self.conta()
            if self.fine.wait(PAUSA):
                return
        STATO.update(ultimo=time.time(), durata_giro=round(time.time() - inizio), errore="")

    def _lavora(self) -> None:
        falliti = 0
        self.conta()
        while not self.fine.is_set():
            if not self.accesa():
                self.fine.wait(1)
                continue
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge", headless=True)
                    page = browser.new_page(locale="it-IT", viewport={"width": 1366, "height": 900})
                    while self.accesa() and not self.fine.is_set():
                        inizio = time.time()
                        self._giro(page)
                        falliti = 0
                        if time.time() - self.prezzi.salvata > 300 or not self.prezzi.file.exists():
                            self.prezzi.salva()
                        while time.time() - inizio < self.ogni() and self.accesa() and not self.fine.wait(.5):
                            pass
                    browser.close()
            except Exception as e:  # un problema qui non deve fermare gli altri controlli
                falliti += 1
                msg = str(e) if isinstance(e, RuntimeError) else "Le ricerche non si caricano" if isinstance(e, PWError) else f"Ricerche: errore imprevisto ({type(e).__name__})"
                if self.fine.is_set():
                    break
                if msg != STATO["errore"]:
                    self.registra(msg + ". Riprovo più tardi.")
                STATO["errore"] = msg + "."
                self.fine.wait(min(1800, 60 * 2 ** min(falliti - 1, 5)))
        try:
            self.prezzi.salva()
        except OSError:
            pass

    def chiudi(self) -> None:
        self.fine.set()
        self.filo.join(8)
