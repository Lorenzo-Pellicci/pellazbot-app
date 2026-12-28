"""Ricerca di possibili errori di prezzo su Amazon.it con Keepa (servizio a pagamento, serve una chiave API).

Keepa segnala soltanto: il prezzo si rilegge sempre su Amazon prima di comprare. Documentazione: https://keepa.com/api-docs/
"""
from __future__ import annotations

import gzip
import html
import json
import math
import queue
import re
import threading
import time
import urllib.error
import urllib.request

API = "https://api.keepa.com"
ITALIA, AMAZON = 8, 0        # amazon.it; prezzo di Amazon, non dei venditori terzi
MESE, TRIMESTRE = 2, 3       # medie a 31 e 90 giorni
COSTO = 5                    # gettoni per ogni ricerca
RITMO_MIN = 60               # secondi
PAGINA = 150                 # offerte al massimo per ogni risposta
PER_GIRO = 5                 # articoli da verificare su Amazon a ogni ricerca, i più scontati
SCADENZA = 1800              # secondi dopo i quali una segnalazione è vecchia

BASE = {"acceso": False, "sconto": 60, "valore_min": 30.0, "massimo": 50.0, "spedizione": 5.0, "al_giorno": 1,
        "parole": "", "escludi": "", "visti": {}, "ordini": {},
        "valore_max": 0.0, "cerca": [], "cerca_acceso": False, "venditori": "amazon", "simili": "avvisa"}  # valore_max 0 = nessun limite; le altre valgono per ricerche.py; simili: no | avvisa | compra
STATO = {"ultimo": 0.0, "prossimo": 0.0, "ritmo": 0, "letti": 0, "buoni": 0, "errore": ""}


class Errore(Exception):
    def __init__(self, msg: str, definitivo: bool = False, attesa: float = 0):
        super().__init__(msg)
        self.definitivo, self.attesa = definitivo, attesa


def ritmo(r: dict) -> int:
    """Secondi tra due ricerche, per non finire i gettoni dell'abbonamento."""
    al_minuto = max(0, (r.get("refillRate") or 0) - round(r.get("tokenFlowReduction") or 0))
    return max(RITMO_MIN, math.ceil(COSTO / al_minuto * 60)) if al_minuto else 3600


def chiedi(chiave: str, cosa: str, dati: dict | None = None) -> dict:
    """Una richiesta a Keepa. Gli errori non contengono mai l'indirizzo, perché dentro c'è la chiave."""
    corpo = json.dumps(dati).encode() if dati is not None else None
    richiesta = urllib.request.Request(f"{API}/{cosa}?key={urllib.request.quote(chiave, safe='')}", corpo,
                                       {"Accept-Encoding": "gzip", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(richiesta, timeout=40) as risposta:
            return _json(risposta)
    except urllib.error.HTTPError as e:
        try:
            r = _json(e)
        except (OSError, ValueError, EOFError):
            r = {}
        errore = r.get("error") or {}
        if e.code == 402 or e.code == 400 and '"key"' in str(errore.get("details")):
            raise Errore("Keepa non accetta la chiave: controllala, e controlla che l'abbonamento sia attivo.", True) from None
        if e.code == 429:
            mancano = max(0, COSTO - (r.get("tokensLeft") or 0))
            raise Errore("Gettoni di Keepa finiti: aspetto che si ricarichino.",
                         attesa=max(60, mancano / max(1, r.get("refillRate") or 1) * 60)) from None
        if e.code in (400, 405):
            raise Errore(f"Keepa non accetta la ricerca: {str(errore.get('message') or e.code)[:150]}", True) from None
        raise Errore(f"Keepa risponde con errore {e.code}.") from None
    except (OSError, ValueError, EOFError) as e:
        raise Errore(f"Keepa non risponde ({type(e).__name__}).") from None


def _json(risposta) -> dict:
    b = risposta.read()
    r = json.loads(gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b)
    if not isinstance(r, dict):
        raise ValueError("risposta inattesa")
    return r


def ricerca(k: dict, parola: str = "") -> dict:
    """Prezzi di Amazon scesi molto nelle ultime 24 ore, al minimo da 90 giorni, dal più recente."""
    return {**({"titleSearch": parola} if parola else {}), "page": 0, "domainId": ITALIA, "priceTypes": [AMAZON], "dateRange": 0, "sortType": 1,
            "isFilterEnabled": True, "isLowest90": True, "hasReviews": True, "filterErotic": True, "mustHaveAmazonOffer": True,
            "isRangeEnabled": True, "currentRange": [1, round(k["massimo"] * 100)],
            "deltaPercentRange": [max(10, k["sconto"] - 20), 100]}  # largo: il confronto severo è in `candidati`


def _parole(testo: str) -> list[str]:
    return [p.strip().lower() for p in testo.split(",") if p.strip()]


def _contiene(titolo: str, parola: str) -> bool:
    """Parola intera: «ram» non deve trovare «ceramica»."""
    return re.search(rf"(?<!\w){re.escape(parola)}(?!\w)", titolo) is not None


def adatto(k: dict, asin: str, nome: str, prezzo: float, media: float, esclusi: set[str], ora: float) -> float:
    """Il prezzo massimo a cui comprarlo se il calo rientra nelle regole, altrimenti 0."""
    tetto, visto, titolo = round(min(media * (1 - k["sconto"] / 100), k["massimo"]), 2), k["visti"].get(asin), nome.lower()
    solo, mai = _parole(k["parole"]), _parole(k["escludi"])
    if (prezzo > tetto or media < k["valore_min"] or k["valore_max"] and media > k["valore_max"] or asin in esclusi or asin in k["ordini"]
            or visto and prezzo >= visto["prezzo"] and ora - visto["ora"] < 86400
            or solo and not any(_contiene(titolo, p) for p in solo) or any(_contiene(titolo, p) for p in mai)):
        return 0.0
    return tetto


def candidati(risposta: dict, k: dict, esclusi: set[str], ora: float) -> list[dict]:
    """Gli articoli il cui prezzo è crollato rispetto alla media più bassa tra 31 e 90 giorni, dal più scontato."""
    trovati, famiglie = [], set()
    for d in (risposta.get("deals") or {}).get("dr") or []:
        try:
            asin, attuale = str(d["asin"]).upper(), d["current"][AMAZON]
            medie = d["avg"][MESE][AMAZON], d["avg"][TRIMESTRE][AMAZON]
            nome = html.unescape(re.sub(r"<[^>]+>", "", str(d.get("title") or asin))).strip()[:120]
            if not re.fullmatch(r"[A-Z0-9]{10}", asin) or attuale <= 0 or min(medie) <= 0:
                continue
        except (KeyError, IndexError, TypeError):
            continue
        prezzo, media = attuale / 100, min(medie) / 100
        tetto = adatto(k, asin, nome, prezzo, media, esclusi, ora)
        if not tetto:
            continue
        trovati.append({"asin": asin, "nome": nome, "foto": "", "prezzo_max": tetto, "quantita": 1, "spedizione_max": k["spedizione"],
                        "venditori": "amazon", "stato": "attivo", "nota": "", "di_passaggio": True,
                        "keepa": {"prezzo": prezzo, "media": media, "famiglia": d.get("parentAsin") or asin}})
    trovati.sort(key=lambda p: p["keepa"]["prezzo"] / p["keepa"]["media"])
    unici = []
    for p in trovati:  # una sola variante (colore, taglia) dello stesso articolo
        if p["keepa"]["famiglia"] not in famiglie:
            famiglie.add(p["keepa"]["famiglia"])
            unici.append(p)
    return unici[:PER_GIRO]


class Caccia:
    """Interroga Keepa in secondo piano; il motore prende gli articoli da verificare con `prossimo()`."""

    def __init__(self, conf, chiave, esclusi, registra, spegni):
        self.conf, self.chiave, self.esclusi, self.registra, self.spegni = conf, chiave, esclusi, registra, spegni
        self.coda: queue.Queue = queue.Queue()
        self.in_coda: set[str] = set()
        self.fine = threading.Event()
        STATO.update(prossimo=0.0, errore="")
        threading.Thread(target=self._lavora, daemon=True).start()

    def accesa(self) -> bool:
        return bool(self.conf()["acceso"])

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

    def _lavora(self) -> None:
        falliti, giro, troppe = 0, 0, False
        while not self.fine.is_set():
            if not self.accesa():
                STATO["prossimo"] = 0.0
                self.fine.wait(1)
                continue
            try:
                k = self.conf()
                parole = _parole(k["parole"])
                # con una parola cerca solo quella; con più parole le alterna solo se la ricerca generale non ci sta in una pagina
                parola = parole[giro % len(parole)] if parole and (len(parole) == 1 or troppe) else ""
                r = chiedi(self.chiave(), "deal", ricerca(k, parola))
                giro += 1
                troppe = troppe or not parola and len((r.get("deals") or {}).get("dr") or []) >= PAGINA
                buoni = candidati(r, k, self.esclusi() | self.in_coda, time.time())
                attesa, falliti = ritmo(r), 0
                STATO.update(ultimo=time.time(), ritmo=attesa, letti=len((r.get("deals") or {}).get("dr") or []), buoni=len(buoni), errore="")
                if self.fine.is_set():
                    return
                if buoni:
                    self.registra(f"Keepa: {len(buoni)} possibili errori di prezzo, li verifico su Amazon.")
                for p in buoni:
                    self.metti(p)
            except Errore as e:
                if str(e) != STATO["errore"]:
                    self.registra(str(e))
                STATO["errore"] = str(e)
                if e.definitivo:
                    self.spegni(str(e))
                    continue
                falliti += 1
                attesa = max(e.attesa, min(1800, 60 * 2 ** min(falliti - 1, 5)))
            except Exception as e:  # una risposta strana non deve fermare gli altri controlli
                falliti += 1
                STATO["errore"] = f"Risposta di Keepa non riconosciuta ({type(e).__name__})."
                self.registra(STATO["errore"])
                attesa = min(1800, 60 * 2 ** min(falliti, 5))
            STATO["prossimo"] = time.time() + attesa
            while time.time() < STATO["prossimo"] and self.accesa() and not self.fine.wait(.5):
                pass

    def chiudi(self) -> None:
        self.fine.set()
        STATO["prossimo"] = 0.0
