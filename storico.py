"""Memoria per l'HUD: come cambiano i prezzi dei prodotti seguiti e quali ordini sono partiti. Resta tutto in dati/.

Un guasto qui non deve mai fermare un acquisto: gli errori del disco si ignorano.
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

VUOTO = 7200            # secondi senza letture oltre i quali non so com'era il prezzo: il bot era fermo
MAX_TRATTI = 500        # per prodotto
MAX_ORDINI = 500
SCADE = 180 * 86400     # un prodotto non più seguito si dimentica dopo sei mesi

_BLOCCO = threading.RLock()
_PREZZI: dict = {"cartella": None, "dati": {}, "scritto": 0.0, "sporco": False}
_ORDINI: dict = {"cartella": None, "dati": [], "versione": 0}


def _leggi(f: Path, vuoto):
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return d if isinstance(d, type(vuoto)) else vuoto
    except (OSError, ValueError):
        return vuoto


def _scrivi(f: Path, dati) -> bool:
    try:
        f.parent.mkdir(exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(dati, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        for giro in range(5):
            try:
                tmp.replace(f)
                return True
            except PermissionError:  # l'antivirus può tenerlo aperto per un attimo
                time.sleep(.05 * (giro + 1))
    except OSError:
        pass
    return False


# --------------------------------------------------------------------------- prezzi: tratti [da, a, prezzo], prezzo nullo = non in vendita

def _prezzi(cartella: Path) -> dict:
    if _PREZZI["cartella"] != cartella:
        _PREZZI.update(cartella=cartella, dati=_leggi(cartella / "storia.json", {}), scritto=time.time(), sporco=False)
    return _PREZZI["dati"]


def segna(cartella: Path, asin: str, prezzo: float | None) -> None:
    ora = int(time.time())
    with _BLOCCO:
        tratti = _prezzi(cartella).setdefault(asin, [])
        ultimo = tratti[-1] if tratti else None
        if ultimo and ora - ultimo[1] < VUOTO:
            ultimo[1] = ora
            if ultimo[2] != prezzo:
                tratti.append([ora, ora, prezzo])
        else:
            tratti.append([ora, ora, prezzo])
        del tratti[:-MAX_TRATTI]
        _PREZZI["sporco"] = True
        if ora - _PREZZI["scritto"] > 60:
            scrivi(cartella)


def scrivi(cartella: Path) -> None:
    with _BLOCCO:
        dati = _prezzi(cartella)
        if _PREZZI["sporco"]:
            for x in [x for x, t in dati.items() if not t or time.time() - t[-1][1] > SCADE]:
                del dati[x]
            _PREZZI.update(scritto=time.time(), sporco=not _scrivi(cartella / "storia.json", dati))


def storia(cartella: Path, asin: str) -> list[list]:
    with _BLOCCO:
        return [list(t) for t in _prezzi(cartella).get(asin, [])]


# --------------------------------------------------------------------------- ordini

def _ordini(cartella: Path, prodotti=()) -> list[dict]:
    if _ORDINI["cartella"] != cartella:
        f = cartella / "ordini.json"
        nuovi = not f.exists()
        _ORDINI.update(cartella=cartella, dati=dal_registro(cartella, prodotti) if nuovi else _leggi(f, []), versione=_ORDINI["versione"] + 1)
        if nuovi and _ORDINI["dati"]:
            _scrivi(f, _ORDINI["dati"])
    return _ORDINI["dati"]


def ordini(cartella: Path, prodotti=()) -> list[dict]:
    with _BLOCCO:
        return [dict(o) for o in _ordini(cartella, prodotti)]


def versione(cartella: Path, prodotti=()) -> int:
    with _BLOCCO:
        _ordini(cartella, prodotti)
        return _ORDINI["versione"]


def _salva_ordini(cartella: Path) -> None:
    del _ORDINI["dati"][:-MAX_ORDINI]
    _ORDINI["versione"] += 1
    _scrivi(cartella / "ordini.json", _ORDINI["dati"])


def nuovo_ordine(cartella: Path, **d) -> int:
    with _BLOCCO:
        tutti = _ordini(cartella)
        n = max((o["id"] for o in tutti), default=0) + 1
        tutti.append({"id": n, "ora": int(time.time()), **d})
        _salva_ordini(cartella)
        return n


def cambia_ordine(cartella: Path, n: int, **d) -> bool:
    with _BLOCCO:
        o = next((o for o in _ordini(cartella) if o["id"] == n), None)
        if o:
            o.update(d)
            _salva_ordini(cartella)
        return bool(o)


def togli_ordine(cartella: Path, n: int) -> None:
    with _BLOCCO:
        _ordini(cartella)[:] = [o for o in _ordini(cartella) if o["id"] != n]
        _salva_ordini(cartella)


def dal_registro(cartella: Path, prodotti=()) -> list[dict]:
    """Gli ordini fatti prima che esistesse questo archivio, ricostruiti dal registro."""
    try:
        testo = (cartella / "registro.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    conosciuti, trovati = {p["nome"]: p for p in prodotti}, []
    for m in re.finditer(r"^(\d\d/\d\d \d\d:\d\d:\d\d)  Premo il pulsante dell'ordine(?: dopo ([\d,]+) secondi)?, totale ([\d.,]+) €\.$(.*?)(?=^\d\d/\d\d \d\d:\d\d:\d\d  Premo il|\Z)",
                         testo, re.M | re.S):
        quando, secondi, totale, dopo = m.groups()
        anno = time.localtime().tm_year
        try:
            ora = time.mktime(time.strptime(f"{anno}/{quando}", "%Y/%d/%m %H:%M:%S"))
            if ora > time.time() + 86400:
                ora = time.mktime(time.strptime(f"{anno - 1}/{quando}", "%Y/%d/%m %H:%M:%S"))
        except ValueError:
            continue
        a = re.search(r"  AVVISO: (.+?)\n\n(.+)", dopo)
        nome, esito = (a.group(1).strip(), a.group(2)) if a else ("Prodotto non riconosciuto", "")
        p = conosciuti.get(nome, {})
        trovati.append({"id": len(trovati) + 1, "ora": int(ora), "asin": p.get("asin", ""), "nome": nome, "foto": p.get("foto", ""), "pezzi": 1,
                        "totale": float(totale.replace(".", "").replace(",", ".")), "secondi": float(secondi.replace(",", ".")) if secondi else None,
                        "esito": "acquistato" if esito.startswith("ORDINAT") else "non_pagato" if "RIFIUTATO" in esito else "da_verificare"})
    return trovati[-MAX_ORDINI:]
