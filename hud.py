"""HUD di PELLAZBOT: interfaccia locale per acquisti.py.  Si apre con l'icona PELLAZBOT.

Risponde solo a questo PC (127.0.0.1). Ogni comando richiede una chiave casuale, diversa a ogni avvio e scritta solo
nella pagina dell'HUD: un sito aperto nel browser non può dare ordini al programma.
"""
from __future__ import annotations

import json
import shutil
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import acquisti as a
import aggiorna
import keepa
import ricerche
import storico as archivio

PORTA = 5190
PORTA_TELEFONO = 8443           # porta di Tailscale: la 443 può essere già usata da altro
MAX_LINK = 150
PAGINA = Path(__file__).resolve().parent / "hud.html"
ICONA = PAGINA.with_name("icona.png")
CHIAVE = secrets.token_urlsafe(24)
AVVIO = secrets.token_hex(4)
VERSIONE = aggiorna.stato(PAGINA.parent)   # letta all'accensione: gli aggiornamenti si installano solo lì

EVENTI: deque = deque(maxlen=300)
_numero = 0
_lavoro = threading.Lock()      # un solo lavoro alla volta: monitoraggio, prova o accesso
MODO = {"modo": "", "solo": ()}             # "" | prova | cassa | reale | accesso
ACCESSO_FATTO = threading.Event()


def genere(msg: str) -> str:
    """Di che cosa parla una riga del registro: ne decide icona e colore."""
    for nome, segno in (("male", r"RIFIUTATO|Interrotto|^Errore|non inviata|non riuscit|Rallento|si è chiuso"), ("ordine", r"\bORDINAT[OI]\b|Premo il pulsante|confermato l'ordine"),
                        ("corsia", r"corsia veloce|Ci riprovo appena"), ("attento", r"^AVVISO|La banca chiede|conferma non ancora|Amazon chiede|Non risulti|non spedi"),
                        ("lista", r"^Lista «"), ("prezzo", r"disponibile a \d|non disponibile")):
        if re.search(segno, msg):
            return nome
    return "info"


def senti(msg: str) -> None:
    global _numero
    tipo = "avviso" if msg.startswith("AVVISO: ") else "errore" if "non inviata" in msg or msg.startswith("Errore") else "info"
    with a.SERRATURA:
        _numero += 1
        EVENTI.append({"id": _numero, "ora": time.strftime("%H:%M:%S"), "tipo": tipo, "genere": genere(msg), "testo": msg.removeprefix("AVVISO: ")})


def storico() -> None:
    """Le ultime righe del registro, per non partire da un foglio bianco."""
    f = a.DATI / "registro.log"
    if f.exists():
        for riga in f.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]:
            m = re.match(r"\d\d/\d\d (\d\d:\d\d:\d\d)  (?!AVVISO)(.+)", riga)
            if m:
                senti(m.group(2))
                EVENTI[-1].update(ora=m.group(1), tipo="vecchio")


def esegui(modo: str, funzione, solo: tuple = ()) -> None:
    """Fa partire un lavoro in secondo piano. ValueError se ce n'è già uno."""
    if not _lavoro.acquire(blocking=False):
        raise ValueError("C'è già un'attività in corso: prima fermala.")
    a.FERMA.clear()
    ACCESSO_FATTO.clear()
    MODO.update(modo=modo, solo=solo)

    def corri():
        try:
            funzione()
        except Exception as e:  # il lavoro finisce, l'HUD resta in piedi
            a.registra(f"Errore: {(str(e) or type(e).__name__).splitlines()[0][:200]}")
        finally:
            a.STATO.update(fase="fermo", asin="", prossimo=0.0)
            MODO.update(modo="", solo=())
            _lavoro.release()
    threading.Thread(target=corri, daemon=True).start()


def stato(da: int) -> dict:
    with a.SERRATURA:
        conf = a.leggi()
        return {"avvio": AVVIO, "versione": VERSIONE, "ora": time.time(), **MODO, **a.STATO, "fermando": bool(MODO["modo"]) and a.FERMA.is_set(),
                "intervallo": max(a.INTERVALLO_MIN, conf["intervallo"]), "spesa_massima": conf["spesa_massima_totale"], "finestra": bool(conf.get("finestra")), "oltre_rifiuto": bool(conf.get("oltre_rifiuto")), "scollegati": sorted(a.SCOLLEGATI),
                "speso": a.speso(conf), "automatico": a.password_salvata(), "esito_password": ESITO_PASSWORD, "password_dubbia": bool(conf.get("password_dubbia")) and a.password_salvata(),
                "keepa": {**{x: v for x, v in a.conf_keepa().items() if x not in ("visti", "ordini")}, **keepa.STATO,
                          "chiave": a.segreto_salvato("keepa.bin"), "oggi": a.presi_oggi(conf), "ricerche": dict(ricerche.STATO)},
                "notifiche": stato_canali(), "corsia": conf.get("corsia", 0), "caldi": a.caldi(conf) if MODO["modo"] else {}, "ordini": archivio.versione(a.DATI, conf["prodotti"]),
                "guidato": bool(conf.get("guidato")), "accessi": conf.get("accessi", []), "provato": bool(conf.get("provato")),
                "elenchi": [{**e, "finita": a.completata(e), **{x: v for x, v in a.LISTE.get(e["id"], {}).items() if x in ("ora", "errore", "quanti", "completa")}} for e in conf.get("elenchi", [])],
                "prioritari": a.prioritari(conf), "ritmo_prioritario": a.INTERVALLO_PRIORITARIO, "prodotti": [{**p, "visto": a.VISTO.get(p["asin"])} for p in conf["prodotti"]],
                "eventi": [e for e in EVENTI if e["id"] > da]}


# --------------------------------------------------------------------------- comandi

def avvia(d: dict) -> None:
    modo, conf = d.get("modo"), a.leggi()
    if modo not in ("prova", "cassa", "reale"):
        raise ValueError("Modalità sconosciuta.")
    solo = d.get("solo") or ()
    if not isinstance(solo, (list, tuple)):
        raise ValueError("Prodotti scelti non validi.")
    solo = tuple(str(x) for x in solo)
    for x in solo:  # tutti o nessuno: così non ne resta fuori uno senza che tu lo sappia
        p = next((p for p in conf["prodotti"] if p["asin"] == x), None)
        if not p:
            raise ValueError("Un prodotto scelto non è più nella lista.")
        if p["stato"] != "attivo":
            raise ValueError(f"«{p['nome'][:50]}» non è attivo: prima riattivalo.")
        if a.senza_prezzo(p):
            raise ValueError(f"Prima scrivi il prezzo massimo di «{p['nome'][:50]}».")
        if modo != "cassa" and a.lista_chiusa(conf, p):
            raise ValueError(f"La lista di «{p['nome'][:50]}» ha già raggiunto il limite di acquisti.")
    if not any(p["stato"] == "attivo" and not a.senza_prezzo(p) for p in conf["prodotti"]) and not (modo != "cassa" and (a.conf_keepa()["acceso"] or a.conf_keepa()["cerca_acceso"] or conf.get("elenchi"))):
        raise ValueError("Nessun prodotto attivo: aggiungine uno o riattivalo.")
    if modo == "cassa" and d.get("un_clic_spento") is not True:
        raise ValueError("Prima conferma che 1-Click è disattivato.")
    if modo != "prova":
        spesa = a.importo(d["spesa"]) if "spesa" in d else conf["spesa_massima_totale"]
        if spesa <= a.speso(conf):
            raise ValueError(f"La spesa massima deve superare i {a.euro(a.speso(conf))} già ordinati.")
        if MODO["modo"]:
            raise ValueError("C'è già un'attività in corso: prima fermala.")
        with a.SERRATURA:
            conf["spesa_massima_totale"] = spesa
            a.salva(conf)
    if not conf.get("provato"):
        with a.SERRATURA:
            conf["provato"] = True
            a.salva(conf)
    esegui(modo, lambda: a.monitora_cassa(solo) if modo == "cassa" else a.monitora(modo, solo), solo)


def aggiungi(d: dict) -> dict:
    """Uno o più link, separati da spazi o a capo. Quelli già in lista o non riconosciuti vengono saltati."""
    q, calo = str(d.get("quantita", "1")), str(d.get("calo") or "0").strip().rstrip("%")
    if not calo.isdigit():
        raise ValueError("Scrivi il calo in percentuale, per esempio 50.")
    singoli, senza = d.get("singoli") is True, q == "0"   # zero pezzi = finché ce n'è
    q = str(a.PEZZI_ORDINE) if senza else q
    valori = (0.0 if int(calo) or singoli else a.importo(d.get("prezzo_max", "")), int(q) if q.isdigit() else 0,
              a.importo(d.get("spedizione_max") or "0"), str(d.get("venditori", "")), int(calo))
    quanti = str(d.get("acquisti_max") or "0").strip()
    if not quanti.isdigit() or int(quanti) > 50:
        raise ValueError("Acquisti al massimo: da 1 a 50, oppure vuoto per nessun limite.")
    link = str(d.get("link", "")).split()
    if len(link) > 1:  # negli elenchi incollati ci possono essere anche titoli e altre parole
        link = [x for x in link if "/" in x or re.fullmatch(r"(?=.*\d)[A-Z0-9]{10}", x)]
    if len(link) > MAX_LINK:
        raise ValueError(f"Al massimo {MAX_LINK} link alla volta.")
    aggiunti, saltati, elenchi = 0, [], 0
    for x in link or [""]:
        try:
            if lista := a.codice_elenco(x):
                if senza:
                    raise ValueError("«Finché ce n'è» vale solo per i singoli prodotti, non per una lista intera.")
                a.collega_elenco(lista, a.limiti(*valori, singoli=singoli), int(quanti))
                elenchi += 1
            else:
                a.nuovo_prodotto(x, *valori, senza_fine=senza)
            aggiunti += 1
        except ValueError as e:
            saltati.append(str(e))
    if not aggiunti:
        raise ValueError(saltati[0])
    if len(link) > 1:
        a.registra(f"Aggiunti {aggiunti} prodotti." + (f" Saltati {len(saltati)}, già in lista o con un link non riconosciuto." if saltati else ""))
    return {"aggiunti": aggiunti, "saltati": len(saltati), "elenchi": elenchi}


def elenco(d: dict) -> None:
    if d.get("azione") == "prezzi":
        scritti = d.get("prezzi")
        if not isinstance(scritti, dict) or len(scritti) > a.MAX_ARTICOLI:
            raise ValueError("Prezzi non validi.")
        prezzi = {str(x): a.importo(v) if str(v).strip() else 0.0 for x, v in scritti.items()}
        if any(str(v).strip() and prezzi[str(x)] <= 0 for x, v in scritti.items()):
            raise ValueError("Il prezzo massimo deve essere maggiore di zero, oppure vuoto.")
        return a.prezzi_elenco(str(d.get("id", "")), prezzi)
    if d.get("azione") != "scollega":
        raise ValueError("Azione sconosciuta.")
    a.scollega_elenco(str(d.get("id", "")))


def prodotto(d: dict) -> dict | None:
    azione = d.get("azione")
    if azione == "aggiungi":
        return aggiungi(d)
    with a.SERRATURA:
        conf = a.leggi()
        p = next((p for p in conf["prodotti"] if p["asin"] == d.get("asin")), None)
        if not p:
            raise ValueError("Prodotto non trovato.")
        if p["stato"] == "in_corso" and a.STATO["fase"] in ("acquisto", "password"):
            raise ValueError("Acquisto in corso: aspetta che finisca.")
        if azione == "rimuovi":
            conf["prodotti"].remove(p)
            for e in conf.get("elenchi", []):  # altrimenti la lista lo rimetterebbe
                if e["id"] == p.get("elenco"):
                    e["esclusi"].append(p["asin"])
            a.VISTO.pop(p["asin"], None)
        elif azione == "sospendi":
            if p["stato"] != "attivo":
                raise ValueError("Il prodotto non è attivo.")
            p["stato"], p["nota"] = "sospeso", "Messo in pausa da te."
        elif azione == "riattiva":
            if a.lista_chiusa(conf, p) or p["stato"] in a.ORDINATI and a.completata(a.elenco_di(conf, p)):
                raise ValueError("La sua lista ha già raggiunto il limite di acquisti: prima alzalo, con la matita della lista.")
            a.riattiva(p)
        elif azione == "priorita":
            acceso = d.get("valore") is True
            altri = [q for q in conf["prodotti"] if q is not p and q.get("priorita") and q["stato"] == "attivo"]
            if acceso and len(altri) >= a.MAX_PRIORITARI:
                raise ValueError(f"I prioritari possono essere al massimo {a.MAX_PRIORITARI}: prima togli la priorità a un altro.")
            p["priorita"] = acceso
        elif azione == "modifica":
            pmax, sped, q = a.importo(d.get("prezzo_max", "")), a.importo(d.get("spedizione_max") or "0"), str(d.get("quantita", ""))
            if pmax <= 0:
                raise ValueError("Il prezzo massimo deve essere maggiore di zero.")
            senza = q == "0"
            q = str(a.PEZZI_ORDINE) if senza else q
            if not q.isdigit() or not 1 <= int(q) <= 5:
                raise ValueError("Quantità da 1 a 5.")
            if not senza and p["stato"] not in a.ORDINATI and int(q) <= p.get("presi", 0):
                raise ValueError(f"Ne hai già ordinati {p['presi']}: scegli un numero più alto, oppure rimuovi il prodotto.")
            if pmax != p["prezzo_max"]:  # un massimo scritto a mano sostituisce il calo in percentuale
                p.pop("calo", None)
                p.pop("base", None)
                if p.get("elenco"):
                    p["proprio"] = True  # resta anche se cambiano i limiti della lista
            p.pop("senza_fine", None)
            if senza:
                p["senza_fine"] = True
            p.update(prezzo_max=pmax, spedizione_max=sped, quantita=int(q), venditori=a.regola_venditori(str(d.get("venditori", ""))))
        else:
            raise ValueError("Azione sconosciuta.")
        a.salva(conf)


def impostazioni(d: dict) -> None:
    with a.SERRATURA:
        conf = a.leggi()
        sec = str(d.get("intervallo", conf["intervallo"]))
        if not sec.isdigit() or not a.INTERVALLO_MIN <= int(sec) <= a.INTERVALLO_MAX:
            raise ValueError(f"L'intervallo va da {a.INTERVALLO_MIN} secondi a 24 ore ({a.INTERVALLO_MAX} secondi).")
        spesa = a.importo(d["spesa"]) if "spesa" in d else conf["spesa_massima_totale"]
        conf["intervallo"], conf["spesa_massima_totale"] = int(sec), spesa
        if "corsia" in d:
            if str(d["corsia"]) not in ("0", "10", "20", "30"):
                raise ValueError("La corsia veloce dura 10, 20 o 30 minuti.")
            conf["corsia"] = int(d["corsia"])
        for x in ("finestra", "guidato", "oltre_rifiuto"):
            if isinstance(d.get(x), bool):
                conf[x] = d[x]
        a.salva(conf)


def accedi(d: dict) -> None:
    x = str(d.get("paese") or "")
    if x and x not in a.SITI:
        raise ValueError("Paese sconosciuto.")

    def lavoro():
        if a.finestra_accesso(lambda: ACCESSO_FATTO.is_set() or a.FERMA.is_set(), x) and a.password_salvata():
            a.dubbio_password(True)
        a.SCOLLEGATI.discard(x)
        if ACCESSO_FATTO.is_set():
            with a.SERRATURA:
                conf = a.leggi()
                conf["accessi"] = sorted({*conf.get("accessi", []), x or "it"})
                a.salva(conf)
        a.registra("Finestra di Amazon chiusa.")
    esegui("accesso", lavoro)


def ordine(d: dict) -> None:
    """Segna a mano un ordine annullato su Amazon: esce dai totali della pagina Ordini, non dalla spesa massima."""
    if not isinstance(d.get("id"), int) or not isinstance(d.get("annullato"), bool) or not archivio.cambia_ordine(a.DATI, d["id"], annullato=d["annullato"]):
        raise ValueError("Ordine non trovato.")


ESITO_PASSWORD = {"esito": "", "testo": ""}


def verifica_password() -> None:
    """Prova la password su Amazon, se il bot è fermo: il browser è uno solo."""
    accessi = a.leggi().get("accessi") or ["it"]
    x = "" if "it" in accessi else accessi[0]

    def lavoro():
        a.STATO["fase"] = "verifica"
        try:
            esito, testo = a.prova_password(x)
        except Exception as e:
            esito, testo = "incerta", f"Non riesco ad aprire Amazon ({type(e).__name__}): riprova tra poco."
        ESITO_PASSWORD.update(esito=esito, testo=testo)
        a.registra("Prova della password: " + testo)
    a.PASSWORD_ERRATA.clear(), a.ACCESSI_INCERTI.clear(), a.RISPOSTA.update(detto="")
    ESITO_PASSWORD.update(esito="", testo="")
    esegui("accesso", lavoro)


def password(d: dict) -> None:
    """La password si scrive in una finestra di Windows a parte: dall'HUD non passa mai."""
    if d.get("azione") == "dimentica":
        a.dimentica_password()
        a.dubbio_password(False)
        ESITO_PASSWORD.update(esito="", testo="")
        a.registra("Accesso automatico spento: password cancellata da questo PC.")
        return
    if d.get("azione") == "conferma":  # stesso account di prima
        a.dubbio_password(False)
        return
    if d.get("azione") == "prova":
        if not a.password_salvata():
            raise ValueError("Prima salva la password.")
        return verifica_password()
    prima = (a.DATI / "accesso.bin").stat().st_mtime_ns if a.password_salvata() else 0
    subprocess.run([sys.executable, str(Path(a.__file__).resolve()), "--password"], timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if a.password_salvata() and (a.DATI / "accesso.bin").stat().st_mtime_ns != prima:
        a.PASSWORD_ERRATA.clear(), a.ACCESSI_INCERTI.clear()
        a.dubbio_password(False)
        a.registra("Accesso automatico acceso: password salvata, cifrata su questo PC.")
        try:
            verifica_password()
        except ValueError:  # sta lavorando: il browser è occupato
            ESITO_PASSWORD.update(esito="incerta", testo="Salvata, ma non ancora provata: ferma PELLAZBOT e premi «Prova password».")


def imposta_keepa(d: dict) -> None:
    """Accende, spegne o regola la ricerca dei cali di prezzo. Con `cerca` regola anche le ricerche su Amazon."""
    if d.get("acceso") is False:
        a.salva_keepa(acceso=False, cerca_acceso=False)
        a.registra("Ricerca dei cali di prezzo spenta.")
        return
    cerca = ricerche.testi(d.get("cerca", ""))
    con_keepa = bool(d.get("usa_keepa")) if "cerca" in d else True
    if not cerca and not con_keepa:
        raise ValueError("Scrivi almeno una ricerca.")
    if con_keepa and not a.segreto_salvato("keepa.bin"):
        raise ValueError("Prima collega Keepa con la tua chiave.")

    def intero(campo: str, da: int, fino: int, nome: str) -> int:
        v = str(d.get(campo, "")).strip().rstrip("%")
        if not v.isdigit() or not da <= int(v) <= fino:
            raise ValueError(f"{nome}: da {da} a {fino}.")
        return int(v)
    nuovo = {"sconto": intero("sconto", 30, 95, "Calo minimo"), "al_giorno": intero("al_giorno", 1, 10, "Acquisti al giorno"),
             "valore_min": a.importo(d.get("valore_min", "")), "massimo": a.importo(d.get("massimo", "")), "spedizione": a.importo(d.get("spedizione") or "0"),
             "parole": str(d.get("parole", ""))[:300], "escludi": str(d.get("escludi", ""))[:300]}
    nuovo["valore_max"] = a.importo(d.get("valore_max") or "0")
    if nuovo["massimo"] <= 0:
        raise ValueError("Il prezzo massimo deve essere maggiore di zero.")
    if nuovo["valore_max"] and nuovo["valore_max"] <= nuovo["valore_min"]:
        raise ValueError("Fascia di prezzo: il secondo numero deve essere più alto del primo.")
    minimo = nuovo["valore_min"] * (1 - nuovo["sconto"] / 100)
    if nuovo["massimo"] < minimo:
        raise ValueError(f"Così non comprerebbe mai: con questa fascia e questo calo serve spendere almeno {a.euro(minimo)}.")
    if "cerca" in d:
        nuovo.update(cerca=cerca, cerca_acceso=bool(cerca), venditori="qualsiasi" if d.get("venditori") == "qualsiasi" else "amazon")
        nuovo["simili"] = d["simili"] if d.get("simili") in ("no", "avvisa", "compra") else a.conf_keepa()["simili"]
        if nuovo["simili"] != a.conf_keepa()["simili"]:
            nuovo["visti"] = {}  # ciò che era solo segnalato va rivalutato con la scelta nuova
    a.salva_keepa(acceso=con_keepa, **nuovo)
    keepa.STATO["errore"] = ricerche.STATO["errore"] = ""
    a.registra(f"Ricerca dei cali di prezzo accesa: almeno -{nuovo['sconto']}%, fino a {a.euro(nuovo['massimo'])}.")


def chiave_keepa(d: dict) -> None:
    """La chiave si scrive in una finestra di Windows a parte, come la password."""
    f = a.DATI / "keepa.bin"
    if d.get("azione") == "dimentica":
        a.salva_keepa(acceso=False)
        f.unlink(missing_ok=True)
        a.registra("Keepa scollegato: chiave cancellata da questo PC.")
        return
    prima = f.read_bytes() if f.exists() else None
    subprocess.run([sys.executable, str(Path(a.__file__).resolve()), "--keepa"], timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not f.exists() or f.read_bytes() == prima:
        return
    try:
        r = keepa.chiedi(a.leggi_segreto("keepa.bin"), "token")
    except keepa.Errore as e:
        if e.definitivo:  # chiave sbagliata: tengo quella di prima, se c'era
            f.write_bytes(prima) if prima else f.unlink()
        raise ValueError(str(e)) from None
    keepa.STATO.update(ritmo=keepa.ritmo(r), errore="")
    a.registra(f"Keepa collegato: {r.get('refillRate')} gettoni al minuto, una ricerca ogni {keepa.ritmo(r)} secondi.")


ABBINA = {"bot": "", "codice": "", "errore": ""}   # collegamento di Telegram in corso
_abbina_fine = threading.Event()


def chiedi_segreto(cosa: str) -> str:
    """Apre la finestra di Windows e restituisce ciò che è stato scritto, senza lasciarlo su disco."""
    f = a.DATI / f"{cosa}_nuovo.bin"
    f.unlink(missing_ok=True)
    try:
        subprocess.run([sys.executable, str(Path(a.__file__).resolve()), f"--{cosa}"], timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return a.leggi_segreto(f.name) if f.exists() else ""
    finally:
        f.unlink(missing_ok=True)


def chiedi_json(url: str, dati: dict | None = None, attesa: int = 20) -> dict:
    """Errori senza indirizzo: dentro c'è il token."""
    r = urllib.request.Request(url, json.dumps(dati).encode() if dati is not None else None,
                               {"Content-Type": "application/json", "User-Agent": a.AGENTE_DISCORD})
    try:
        with urllib.request.urlopen(r, timeout=attesa) as risposta:
            return json.load(risposta)
    except urllib.error.HTTPError as e:
        raise ValueError(e.code) from None
    except OSError as e:
        raise ConnectionError(type(e).__name__) from None


def collega_discord() -> None:
    url = chiedi_segreto("discord")
    if not url:
        return
    m = re.fullmatch(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d{5,25})/([\w-]{20,120})/?", url)
    if not m:
        raise ValueError("Non è un webhook di Discord: deve iniziare con https://discord.com/api/webhooks/")
    try:
        nome = str(chiedi_json(f"{a.DISCORD}/api/webhooks/{m[1]}/{m[2]}").get("name") or "webhook")[:80]
    except ValueError:
        raise ValueError("Discord non riconosce questo webhook: copialo di nuovo.") from None
    a.salva_segreto("discord.bin", json.dumps({"id": m[1], "token": m[2]}))
    a.salva_canale("discord", acceso=True, nome=nome)
    a.registra(f"Notifiche Discord collegate: {nome}.")


def collega_telegram() -> None:
    """Il codice nel messaggio dimostra che la chat è la tua: chi scrive altro al bot viene ignorato."""
    token = chiedi_segreto("telegram")
    if not token:
        return
    if not re.fullmatch(r"\d{6,12}:[\w-]{30,60}", token):
        raise ValueError("Non è il token di un bot: ha la forma 123456789:lettere-e-numeri.")
    if token == a.token_telegram():
        raise ValueError("Questo è il bot di Jarvis: viene già usato, non serve collegarlo.")
    try:
        bot = str(chiedi_json(f"{a.TG_API}/bot{token}/getMe")["result"]["username"])
    except (ValueError, KeyError):
        raise ValueError("Telegram non riconosce questo token: copialo di nuovo da @BotFather.") from None
    global _abbina_fine
    _abbina_fine.set()
    _abbina_fine = fine = threading.Event()
    ABBINA.update(bot=bot, codice=secrets.token_hex(4), errore="")
    threading.Thread(target=aspetta_messaggio, args=(token, bot, ABBINA["codice"], fine), daemon=True).start()


def aspetta_messaggio(token: str, bot: str, codice: str, fine: threading.Event) -> None:
    prossimo, scade, errore = 0, time.time() + 300, "Tempo scaduto: riprova."
    while not fine.is_set() and time.time() < scade:
        try:
            r = chiedi_json(f"{a.TG_API}/bot{token}/getUpdates", {"timeout": 5, "offset": prossimo, "allowed_updates": ["message"]})
            for u in r.get("result", []):
                prossimo, m = u["update_id"] + 1, u.get("message") or {}
                if codice in (m.get("text") or "") and not fine.is_set():
                    a.salva_segreto("telegram.bin", json.dumps({"token": token, "chat_id": m["chat"]["id"]}))
                    a.salva_canale("telegram", acceso=True, nome="@" + bot)
                    ABBINA.update(bot="", codice="", errore="")
                    a.registra(f"Notifiche Telegram collegate: @{bot}.")
                    a.telegram("PELLAZBOT collegato: le notifiche arriveranno qui.")
                    return
        except ConnectionError:
            fine.wait(3)
        except (ValueError, KeyError) as e:
            errore = "Questo bot è già usato da un altro programma: creane uno nuovo." if str(e) == "409" else "Telegram non risponde come previsto: riprova."
            break
    if not fine.is_set():
        ABBINA.update(bot="", codice="", errore=errore)


def notifiche(d: dict) -> None:
    azione, canale = d.get("azione"), d.get("canale")
    if azione == "prova":
        arrivati = a.notifica("PELLAZBOT: notifica di prova.")
        if not arrivati:
            raise ValueError("Non è arrivata da nessuna parte: collega Telegram o Discord e controlla il registro.")
        a.registra(f"Notifica di prova inviata su {' e '.join(x.capitalize() for x in arrivati)}.")
    elif azione == "annulla":
        _abbina_fine.set()
        ABBINA.update(bot="", codice="", errore="")
    elif canale not in ("telegram", "discord"):
        raise ValueError("Canale sconosciuto.")
    elif azione == "collega":
        collega_discord() if canale == "discord" else collega_telegram()
    elif azione == "scollega":
        (a.DATI / f"{canale}.bin").unlink(missing_ok=True)
        a.salva_canale(canale, nome="")
        a.registra(f"{canale.capitalize()} scollegato: dati cancellati da questo PC.")
    elif azione == "accendi":
        a.salva_canale(canale, acceso=d.get("valore") is True)
    else:
        raise ValueError("Azione sconosciuta.")


def stato_canali() -> dict:
    c = a.conf_canali()
    for n in c:
        c[n]["proprio"] = a.segreto_salvato(f"{n}.bin")
    try:
        c["telegram"]["jarvis"] = not c["telegram"]["proprio"] and a.bersaglio_telegram() is not None
    except (OSError, ValueError, KeyError):
        c["telegram"]["jarvis"] = False
    return {**c, "abbina": dict(ABBINA)}


COMANDI = {"avvia": avvia, "ordine": ordine, "ferma": lambda d: a.FERMA.set(), "prodotto": prodotto, "elenco": elenco, "impostazioni": impostazioni,
           "accedi": accedi, "accesso_fatto": lambda d: ACCESSO_FATTO.set(), "notifiche": notifiche, "password": password, "keepa": imposta_keepa, "keepa_chiave": chiave_keepa}


# --------------------------------------------------------------------------- server

# --------------------------------------------------------------------------- telefono

def conf_telefono() -> dict:
    """Indirizzo Tailscale di questo PC e telefoni ammessi. Senza il file nessuno entra da fuori."""
    try:
        d = json.loads((a.DATI / "telefono.json").read_text(encoding="utf-8"))
        return {"indirizzo": str(d["indirizzo"]), "dispositivi": [str(x) for x in d["dispositivi"]]}
    except (OSError, ValueError, KeyError, TypeError):
        return {"indirizzo": "", "dispositivi": []}


def solo_dal_pc(comando, dati: dict) -> bool:
    return comando in (accedi, password, chiave_keepa) or comando is notifiche and dati.get("azione") == "collega"


def tailscale(*argomenti: str) -> str:
    exe = shutil.which("tailscale") or str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe")
    r = subprocess.run([exe, *argomenti], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if r.returncode:
        raise ValueError("Tailscale: " + (r.stderr or r.stdout).strip()[:300])
    return r.stdout


def collega_telefono() -> str:
    """Apre l'HUD ai soli telefoni dello stesso utente Tailscale. Restituisce l'indirizzo."""
    try:
        rete = json.loads(tailscale("status", "--json"))
        servizi = json.loads(tailscale("serve", "status", "--json") or "{}") or {}
    except OSError:
        raise ValueError("Tailscale non è installato su questo PC.") from None
    io = rete["Self"]
    indirizzo = f"{io['DNSName'].rstrip('.')}:{PORTA_TELEFONO}"
    telefoni = [p for p in (rete.get("Peer") or {}).values() if p.get("UserID") == io["UserID"] and p.get("OS") in ("iOS", "android")]
    if not telefoni:
        raise ValueError("Non trovo telefoni nella tua rete Tailscale: apri l'app sul telefono con lo stesso account.")
    if (servizi.get("AllowFunnel") or {}).get(indirizzo):
        raise ValueError("Questa porta è aperta a tutto internet (Funnel): prima chiudila.")
    destinazione = f"http://127.0.0.1:{PORTA}"
    pagine = ((servizi.get("Web") or {}).get(indirizzo) or {}).get("Handlers") or {}
    if pagine and pagine != {"/": {"Proxy": destinazione}} or str(PORTA_TELEFONO) in (servizi.get("TCP") or {}) and not pagine:
        raise ValueError(f"La porta {PORTA_TELEFONO} di Tailscale è già usata da un altro programma.")
    a.DATI.mkdir(exist_ok=True)
    (a.DATI / "telefono.json").write_text(json.dumps({"indirizzo": indirizzo, "dispositivi": [ip for p in telefoni for ip in p["TailscaleIPs"]]}), encoding="utf-8")
    if not pagine:
        tailscale("serve", "--bg", f"--https={PORTA_TELEFONO}", destinazione)
    print("  Ammessi: " + ", ".join(p.get("HostName", "?") for p in telefoni))
    return f"https://{indirizzo}/"


class Server(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def rispondi(self, codice: int, corpo: bytes, tipo: str = "application/json; charset=utf-8", **extra) -> None:
        self.send_response(codice)
        for k, v in {"Content-Type": tipo, "Content-Length": str(len(corpo)), "Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff", **extra}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo)

    def json(self, codice: int, dati: dict) -> None:
        self.rispondi(codice, json.dumps(dati, ensure_ascii=False).encode())

    def dal_telefono(self) -> bool:
        """Tailscale aggiunge sempre l'indirizzo di chi chiede; le richieste di questo PC non ce l'hanno."""
        return any(x.lower().startswith(("x-forwarded-", "tailscale-")) for x in self.headers.keys())

    def ammesso(self, con_chiave: bool = True) -> bool:
        porta = self.server.server_port
        if self.dal_telefono():
            t = conf_telefono()
            ok = self.headers.get("Host") == t["indirizzo"] and self.headers.get_all("X-Forwarded-For", []) in [[x] for x in t["dispositivi"]]
        else:
            ok = self.headers.get("Host") in (f"127.0.0.1:{porta}", f"localhost:{porta}")
        if ok and con_chiave:
            ok = secrets.compare_digest(self.headers.get("X-Chiave", "").encode(), CHIAVE.encode())
        if not ok:
            self.json(403, {"errore": "Non autorizzato."})
        return ok

    def do_GET(self):
        percorso, _, query = self.path.partition("?")
        if percorso == "/":
            if self.ammesso(con_chiave=False):
                nonce = secrets.token_urlsafe(16)
                html = PAGINA.read_text(encoding="utf-8").replace("__CHIAVE__", CHIAVE).replace("__NONCE__", nonce)
                self.rispondi(200, html.encode(), "text/html; charset=utf-8", **{
                    "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
                                               "img-src 'self' https://m.media-amazon.com data:; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})
        elif percorso == "/icona.png":
            if self.ammesso(con_chiave=False):
                self.rispondi(200, ICONA.read_bytes(), "image/png")
        elif percorso == "/manifest.webmanifest":
            if self.ammesso(con_chiave=False):
                self.rispondi(200, json.dumps({"name": "PELLAZBOT", "short_name": "PELLAZBOT", "start_url": "/", "display": "standalone", "background_color": "#0c1215",
                                               "theme_color": "#0c1215", "icons": [{"src": "/icona.png", "sizes": "512x512", "type": "image/png"}]}).encode(), "application/manifest+json")
        elif percorso == "/vivo":
            self.json(200, {"nome": "PELLAZBOT"})
        elif percorso == "/api/stato":
            if self.ammesso():
                m = re.search(r"da=(\d{1,9})", query)
                self.json(200, stato(int(m.group(1)) if m else 0))
        elif percorso == "/api/ordini":
            if self.ammesso():
                self.json(200, {"ordini": archivio.ordini(a.DATI, a.leggi()["prodotti"])})
        elif percorso == "/api/storia":
            if self.ammesso():
                m = re.fullmatch(r"x=([A-Z0-9]{10}(?:\.[a-z]{2})?)", query)
                self.json(200, {"tratti": archivio.storia(a.DATI, m.group(1)) if m else []})
        else:
            self.json(404, {"errore": "Non esiste."})

    def do_POST(self):
        if not self.ammesso():
            return
        comando = COMANDI.get(self.path.removeprefix("/api/"))
        lungo = int(self.headers.get("Content-Length") or 0)
        if not comando or lungo > 300000:
            return self.json(404, {"errore": "Comando sconosciuto."})
        try:
            dati = json.loads(self.rfile.read(lungo) or b"{}")
            if not isinstance(dati, dict):
                raise ValueError("Richiesta non valida.")
            if self.dal_telefono() and solo_dal_pc(comando, dati):
                raise ValueError("Questo si fa solo dal PC: lì si apre una finestra di Windows.")
            esito = comando(dati)
            self.json(200, {"ok": True, **(esito if isinstance(esito, dict) else {})})
        except ValueError as e:
            self.json(400, {"errore": str(e)})
        except (OSError, subprocess.SubprocessError) as e:
            self.json(500, {"errore": f"Non riuscito: {type(e).__name__}"})


def apri_finestra(url: str) -> None:
    for base in (r"C:\Program Files (x86)", r"C:\Program Files"):
        edge = Path(base) / r"Microsoft\Edge\Application\msedge.exe"
        if edge.exists():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1440,900"])
            return
    webbrowser.open(url)


def spegni_con_il_programma(server, ingresso: int = 0) -> None:
    """Il programma (programma/PELLAZBOT.pyw) tiene aperto un canale: quando lo chiude, o se si interrompe, finisco il lavoro in corso e mi spengo."""
    try:
        while os.read(ingresso, 1024):
            pass
    except OSError:
        pass
    a.FERMA.set()
    fine = time.time() + a.ATTESA_CONFERMA + 120  # un ordine già iniziato va portato a termine
    while MODO["modo"] and time.time() < fine:
        a.FERMA.set()  # se qualcuno preme Avvia proprio adesso
        time.sleep(0.2)
    server.shutdown()


def main() -> None:
    programma = "--programma" in sys.argv  # avviato da programma/PELLAZBOT.pyw: la finestra la apre lui
    if "--telefono" in sys.argv:
        try:
            print(f"\n  Apri sul telefono, con Tailscale acceso:\n\n  {collega_telefono()}\n")
        except (ValueError, subprocess.SubprocessError) as e:
            print(f"\n  Non riuscito. {e}\n")
            sys.exit(1)
        return
    aggiorna.certificati_validi()
    url = f"http://127.0.0.1:{PORTA}/"
    serratura = socket.socket()
    try:
        serratura.bind(("127.0.0.1", a.PORTA_BLOCCO))
    except OSError:
        try:
            with urllib.request.urlopen(url + "vivo", timeout=3) as r:
                if json.load(r).get("nome") == "PELLAZBOT":
                    if programma:
                        print("È ancora aperto con la vecchia finestra nera: chiudila, poi riapri PELLAZBOT.")
                        sys.exit(1)
                    return apri_finestra(url)
        except (OSError, ValueError):
            pass
        print("PELLAZBOT è già aperto in un'altra finestra (il vecchio menu?). Chiudila e riprova.")
        sys.exit(1)
    a.POPUP = False
    storico()
    a.ASCOLTA.append(senti)
    server = ThreadingHTTPServer(("127.0.0.1", PORTA), Server)
    server.daemon_threads = True
    if programma:
        threading.Thread(target=spegni_con_il_programma, args=(server,), daemon=True).start()
        print(f"PRONTO {url}", flush=True)
    else:
        print(f"\n  PELLAZBOT\n  ---------\n  HUD: {url}\n  Tieni aperta questa finestra: se la chiudi, PELLAZBOT si spegne.\n")
        apri_finestra(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
