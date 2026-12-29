"""Aggiornamento automatico: a ogni accensione prende l'ultima versione pubblicata su GitHub.

Non tocca mai la cartella `dati`, tranne la propria copia di riserva. Non lavora nella cartella di sviluppo, dove c'è `.git`.
Se la versione nuova non si accende, PELLAZBOT.pyw rimette quella di prima e non la riprova.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DEPOSITO = "Lorenzo-Pellicci/pellazbot-app"   # pubblico: contiene solo il programma
ULTIMA = f"https://api.github.com/repos/{DEPOSITO}/commits/main"
ZIP = f"https://codeload.github.com/{DEPOSITO}/zip/"
PESO_MASSIMO = 5_000_000
AMMESSI = re.compile(r"(programma/)?[A-Za-z0-9_-]+\.(py|pyw|html|cmd|md|png|ico)")
SERVONO = {"acquisti.py", "hud.py", "hud.html", "keepa.py", "ricerche.py", "storico.py", "aggiorna.py", "programma/PELLAZBOT.pyw", "programma/pellazbot.ico"}


def contesto() -> ssl.SSLContext:
    """I controlli di sempre, ma senza i certificati scaduti rimasti in Windows: Python si ferma su quelli anche quando il sito ne manda uno valido."""
    c = ssl.create_default_context()
    validi = [der for der, d in zip(c.get_ca_certs(binary_form=True), c.get_ca_certs()) if ssl.cert_time_to_seconds(d["notAfter"]) > time.time()]
    if not validi or len(validi) == len(c.get_ca_certs()):
        return c
    nuovo = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # verifica sito e nome, come quello predefinito
    nuovo.verify_flags = c.verify_flags
    nuovo.load_verify_locations(cadata=b"".join(validi))
    return nuovo


def certificati_validi() -> None:
    """Vale per tutti i collegamenti del programma: aggiornamenti, Telegram, Discord, cambio, Keepa."""
    try:
        urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=contesto())))
    except (OSError, ValueError):
        pass   # resta il comportamento normale


def _con_windows(url: str, attesa: int, intestazioni: dict) -> bytes:
    """Il curl di Windows verifica i certificati con Windows stesso, che scarica da solo quelli mancanti."""
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    r = subprocess.run([str(curl), "--fail", "--silent", "--show-error", "--proto", "=https", "--max-time", str(attesa), "--max-filesize", str(PESO_MASSIMO),
                        *(x for k, v in intestazioni.items() for x in ("--header", f"{k}: {v}")), url],
                       capture_output=True, timeout=attesa + 10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        raise OSError(r.stderr.decode("utf-8", "replace").strip()[:200] or "collegamento non riuscito")
    return r.stdout


def _scarica(url: str, attesa: int, **intestazioni) -> bytes:
    intestazioni = {"User-Agent": "aggiornamento", **intestazioni}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=intestazioni), timeout=attesa, context=contesto()) as r:
            dati = r.read(PESO_MASSIMO + 1)
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLCertVerificationError):
            raise
        dati = _con_windows(url, attesa, intestazioni)
    if len(dati) > PESO_MASSIMO:
        raise ValueError("file troppo grande")
    return dati


def _versione(cartella: Path) -> dict:
    try:
        d = json.loads((cartella / "dati" / "versione.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _segna(cartella: Path, **k) -> None:
    f = cartella / "dati" / "versione.json"
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps({**_versione(cartella), **k}), encoding="utf-8")


def nuova(cartella: Path) -> str:
    """Il codice della versione da installare, vuoto se non ce n'è."""
    if (cartella / ".git").exists():
        return ""
    sha = _scarica(ULTIMA, 5, Accept="application/vnd.github.sha").decode("ascii", "replace").strip()
    v = _versione(cartella)
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) and sha not in (v.get("attuale"), v.get("scartata")) else ""


def apri(pacco: bytes) -> dict[str, bytes]:
    """I file del programma contenuti nello ZIP. ValueError se manca qualcosa o se il codice è rovinato."""
    file, peso = {}, 0
    with zipfile.ZipFile(io.BytesIO(pacco)) as z:
        for i in z.infolist():
            nome = i.filename.partition("/")[2]   # GitHub mette tutto in una cartella
            if not AMMESSI.fullmatch(nome):
                continue
            peso += i.file_size
            if peso > PESO_MASSIMO:
                raise ValueError("file troppo grande")
            file[nome] = z.read(i)
    if SERVONO - file.keys():
        raise ValueError("versione incompleta")
    for nome, dati in file.items():
        if nome.endswith((".py", ".pyw")):
            try:
                compile(dati, nome, "exec")
            except SyntaxError:
                raise ValueError("versione rovinata") from None
    return file


def _scrivi(f: Path, dati: bytes) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".nuovo")
    for attesa in (0.1, 0.2, 0.4, 0.8, 1.5, 0):   # antivirus e ricerca di Windows aprono per un attimo i file appena scritti
        try:
            tmp.write_bytes(dati)
            return os.replace(tmp, f)
        except PermissionError:
            if not attesa:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            time.sleep(attesa)


def _rimetti(cartella: Path) -> None:
    prima = cartella / "dati" / "precedente"
    for f in prima.rglob("*"):
        if f.is_file():
            _scrivi(cartella / f.relative_to(prima), f.read_bytes())


def installa(cartella: Path, file: dict[str, bytes], sha: str) -> None:
    prima = cartella / "dati" / "precedente"
    shutil.rmtree(prima, ignore_errors=True)
    file = {n: d for n, d in file.items() if not (cartella / n).exists() or (cartella / n).read_bytes() != d}   # i file già uguali non si toccano
    for nome in file:
        if (cartella / nome).exists():
            _scrivi(prima / nome, (cartella / nome).read_bytes())
    try:
        for nome, dati in file.items():
            _scrivi(cartella / nome, dati)
    except OSError:
        _rimetti(cartella)
        raise
    _segna(cartella, attuale=sha, prima=_versione(cartella).get("attuale", ""))


def torna(cartella: Path) -> None:
    """La versione appena installata non si accende: rimetto quella di prima."""
    _rimetti(cartella)
    v = _versione(cartella)
    _segna(cartella, attuale=v.get("prima", ""), scartata=v.get("attuale", ""))


def prova(cartella: Path) -> bool:
    """Vero se ha installato una versione nuova. Senza internet, o se qualcosa non va, resta quella che c'è."""
    try:
        sha = nuova(cartella)
        if sha:
            installa(cartella, apri(_scarica(ZIP + sha, 30)), sha)
        _esito(cartella, "")
        return bool(sha)
    except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as e:
        _esito(cartella, str(e)[:200] or type(e).__name__)
        return False


def _esito(cartella: Path, errore: str) -> None:
    """Com'è andata l'ultima ricerca: l'HUD la mostra in Impostazioni."""
    try:
        if not (cartella / ".git").exists():
            _segna(cartella, errore=errore, cercato=int(time.time()))
    except OSError:
        pass


def stato(cartella: Path) -> dict:
    v = _versione(cartella)
    return {"codice": str(v.get("attuale", ""))[:7], "errore": str(v.get("errore", "")), "cercato": v.get("cercato", 0), "sviluppo": (cartella / ".git").exists()}
