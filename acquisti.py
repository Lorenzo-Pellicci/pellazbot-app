"""PELLAZBOT: controlla prodotti esauriti e li compra quando tornano disponibili.

Regole fisse:
  - parte sempre in PROVA: compra solo se scegli la modalità reale;
  - un solo ordine per prodotto, finché non lo riattivi tu. Prima di ordinare lo scrive su disco: se il programma si chiude a metà, non riprova;
  - controlla prezzo e venditore sulla pagina, poi di nuovo il TOTALE alla cassa. Se non riesce a leggerlo, non ordina;
  - non conosce le carte. La password la usa solo se la salvi tu (accesso automatico): resta cifrata da Windows su
    questo PC e viene scritta solo nella pagina di accesso di Amazon;
  - non aggira CAPTCHA o controlli: si ferma e ti avvisa.

Controlla e compra con un browser invisibile. A ordine fatto (o incerto) scrive su Telegram.
L'interfaccia è hud.py; questo file da solo offre il menu testuale di riserva.
"""
from __future__ import annotations

import json
import math
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import Error as PWError
from playwright.sync_api import sync_playwright

import keepa
import storico
import ricerche

BASE = "https://www.amazon.it"
# Gli altri paesi: il codice di prodotti e liste finisce con «.de», «.fr»… Senza finale è Amazon.it
SITI = {**{x: f"https://www.amazon.{x}" for x in ("de", "fr", "es", "nl")}, "uk": "https://www.amazon.co.uk"}
CAMBIO = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"   # sterline per un euro, ogni giorno lavorativo
DATI = Path(__file__).resolve().parent / "dati"
INTERVALLO_MIN = 30        # secondi: sotto questo valore non si scende (sotto i 60 Amazon può chiedere più CAPTCHA)
INTERVALLO_MAX = 86400
INTERVALLO_PRIORITARIO = 15
MAX_PRIORITARI = 2
MAX_CALDI = 3              # prodotti insieme nella corsia veloce, oltre ai prioritari
PEZZI_ORDINE = 5           # pezzi al massimo in un solo ordine
RIPROVA_LENTA = 60         # finita la corsia veloce, secondi tra due tentativi su un prodotto che risulta disponibile ma sfuma sempre
PAUSA_TRA_PRODOTTI = 2     # secondi tra un controllo e il successivo, qualunque sia il prodotto
ATTESA_CASSA = 45          # secondi per riconoscere la pagina della cassa
ATTESA_UTENTE = 600        # secondi per scrivere password o codice nella finestra
AVVISO_DOPO = 10           # secondi senza conferma dopo i quali ti scrive comunque
ATTESA_BLOCCATA = 20       # secondi con la pagina della banca in errore dopo i quali smetto di aspettare
ATTESA_CONFERMA = 300      # secondi per la conferma dell'ordine (anche approvazione della banca)
PORTA_BLOCCO = 51874       # impedisce di avviare due copie insieme
TG_API = "https://api.telegram.org"
DISCORD = "https://discord.com"
AGENTE_DISCORD = "DiscordBot (local, 1.0)"   # Discord rifiuta i programmi che non si presentano così
TG_CHAT = Path.home() / ".jarvis-hud" / "telegram.json"  # bot e chat di Jarvis, se ci sono: solo letti

PREDEFINITE = {"intervallo": 90, "spesa_massima_totale": 0.0, "corsia": 20, "prodotti": []}

MAX_ELENCHI = 3            # Liste dei desideri collegate
MAX_ARTICOLI = 200         # articoli letti da ogni lista
RIPASSO = 3600             # ogni quanto apro comunque la pagina di un articolo che la lista tiene già d'occhio
RITMO_RICERCHE = 120       # secondi almeno tra due giri di ricerche, qualunque sia l'intervallo dei prodotti
RIPROVA_LISTA = 120        # nei limiti secondo la lista ma non comprabile (per esempio altro venditore): riguardo la pagina dopo

# Usati dall'HUD, che gira nello stesso programma
FERMA = threading.Event()        # chiesto di fermarsi: vale tra un controllo e l'altro, mai a metà di un ordine
SERRATURA = threading.RLock()    # modifiche alla lista da HUD e motore insieme
STATO = {"fase": "fermo", "asin": "", "prossimo": 0.0, "durata": 1.0}   # fermo | controllo | acquisto | password | attesa
VISTO: dict[str, dict] = {}      # ultimo controllo di ogni prodotto
LISTE: dict[str, dict] = {}      # ultima lettura di ogni Lista dei desideri
CALDI: dict[str, float] = {}     # corsia veloce: prodotto appena tornato e non preso -> fino a quando lo controllo più spesso
TENTATI: dict[str, tuple[float, float]] = {}     # acquisti sfumati di fila, prima di premere il pulsante dell'ordine: primo e ultimo
AVVISATI: dict[str, float] = {}     # quando ho scritto l'ultima volta che un prodotto è sfumato
SCOLLEGATI: set[str] = set()     # paesi in cui, in questa sessione, Amazon non ti riconosce
ASCOLTA: list = []               # funzioni che ricevono ogni riga del registro
POPUP = True                     # finestrelle di Windows (l'HUD mostra gli avvisi da sé)
_MEMORIA: dict = {}


# --------------------------------------------------------------------------- dati

def leggi() -> dict:
    """Sempre lo stesso oggetto: le modifiche fatte dall'HUD valgono subito anche per il motore già avviato."""
    with SERRATURA:
        f = DATI / "prodotti.json"
        if _MEMORIA.get("file") != f:
            letto, rovinato = {}, False
            if f.exists():
                letto = _json_valido(f)
                if letto is None:
                    letto, rovinato = _json_valido(DATI / COPIA), True
                if letto is None:  # ripartire da zero dimenticherebbe gli ordini già fatti
                    raise RuntimeError("dati/prodotti.json è rovinato e non c'è una copia leggibile.")
            _MEMORIA.update(file=f, conf={**json.loads(json.dumps(PREDEFINITE)), **letto})
            if rovinato:
                f.replace(DATI / "prodotti.rovinato.json")
                salva(_MEMORIA["conf"])
                registra("La lista dei prodotti era rovinata: ho ripreso la copia di sicurezza.")
        return _MEMORIA["conf"]


def _json_valido(f: Path) -> dict | None:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("prodotti", []), list) else None
    except (OSError, ValueError):
        return None


COPIA = "prodotti.copia.json"


def salva(conf: dict) -> None:
    with SERRATURA:
        DATI.mkdir(exist_ok=True)
        testo = json.dumps(conf, ensure_ascii=False, indent=2)
        for nome in (COPIA, "prodotti.json"):  # prima la copia: così non è mai più vecchia, nemmeno se il PC si spegne qui
            tmp = DATI / "prodotti.tmp"
            with tmp.open("w", encoding="utf-8") as f:
                f.write(testo)
                f.flush()
                os.fsync(f.fileno())
            for giro in range(10):
                try:
                    tmp.replace(DATI / nome)
                    break
                except PermissionError:  # l'antivirus può tenere aperto il file per un attimo
                    if giro == 9:
                        raise
                    time.sleep(.1)
        _MEMORIA.update(file=DATI / "prodotti.json", conf=conf)


def registra(msg: str) -> None:
    riga = time.strftime("%d/%m %H:%M:%S  ") + msg
    print(riga, flush=True)
    DATI.mkdir(exist_ok=True)
    with (DATI / "registro.log").open("a", encoding="utf-8") as f:
        f.write(riga + "\n")
    for senti in ASCOLTA:
        senti(msg)


def avvisa(msg: str) -> None:
    """Suono e finestra di Windows, senza fermare il programma."""
    registra("AVVISO: " + msg)
    if not POPUP or sys.platform != "win32":
        return

    def finestra():
        import ctypes
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        ctypes.windll.user32.MessageBoxW(0, msg, "PELLAZBOT", 0x40 | 0x40000 | 0x10000)
    threading.Thread(target=finestra, daemon=True).start()


def token_telegram() -> str:
    val = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not val and sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                val = str(winreg.QueryValueEx(k, "TELEGRAM_BOT_TOKEN")[0])
        except OSError:
            pass
    return val.strip()


def conf_canali() -> dict:
    c = leggi().get("canali", {})
    return {n: {"acceso": True, "nome": "", **c.get(n, {})} for n in ("telegram", "discord")}


def salva_canale(canale: str, **cambi) -> None:
    with SERRATURA:
        conf = leggi()
        conf["canali"] = conf_canali()
        conf["canali"][canale].update(cambi)
        salva(conf)


def bersaglio_telegram() -> tuple[str, object] | None:
    """Token e chat: il bot collegato dall'HUD oppure, se non c'è, quello di Jarvis quando è su questo PC."""
    if segreto_salvato("telegram.bin"):
        d = json.loads(leggi_segreto("telegram.bin"))
        return d["token"], d["chat_id"]
    try:
        chat = json.loads(TG_CHAT.read_text(encoding="utf-8"))["chat_id"]
    except (OSError, ValueError, KeyError):
        return None
    token = token_telegram()
    return (token, chat) if token else None


def _invia(canale: str, prepara) -> bool:
    """Fino a tre tentativi. Se non riesce lo scrive nel registro (mai token o indirizzi) e non ferma niente."""
    errore = ""
    for giro in range(3):
        attesa = 2.0
        try:
            url, dati, intestazioni = prepara()
            r = urllib.request.Request(url, json.dumps(dati).encode(), {"Content-Type": "application/json", **intestazioni})
            with urllib.request.urlopen(r, timeout=15) as risposta:
                corpo = risposta.read()
                if risposta.status == 204 or json.loads(corpo or b"{}").get("ok", canale == "Discord"):
                    return True
        except urllib.error.HTTPError as e:
            errore = f"errore {e.code}"
            if e.code in (400, 401, 403, 404):  # collegamento sbagliato o cancellato: inutile insistere
                errore += ", ricollega il canale da «Impostazioni»"
                break
            if e.code == 429:
                try:
                    attesa = min(10.0, float(e.headers.get("Retry-After") or 2))
                except ValueError:
                    pass
        except Exception as e:  # la notifica non deve mai disturbare un acquisto
            errore = type(e).__name__
        if giro < 2:
            time.sleep(attesa)
    registra(f"Notifica {canale} non inviata: {errore or 'rifiutata'}")
    return False


def telegram(msg: str) -> bool:
    try:
        dove = bersaglio_telegram()
    except (OSError, ValueError, KeyError):
        registra("Notifica Telegram non inviata: collegamento non leggibile, rifallo da «Impostazioni».")
        return False
    if not dove:
        return False
    return _invia("Telegram", lambda: (f"{TG_API}/bot{dove[0]}/sendMessage", {"chat_id": dove[1], "text": msg}, {}))


def discord(msg: str) -> bool:
    if not segreto_salvato("discord.bin"):
        return False
    try:
        d = json.loads(leggi_segreto("discord.bin"))
        url = f"{DISCORD}/api/webhooks/{d['id']}/{d['token']}"
    except (OSError, ValueError, KeyError):
        registra("Notifica Discord non inviata: collegamento non leggibile, rifallo da «Impostazioni».")
        return False
    return _invia("Discord", lambda: (url, {"content": msg[:1900], "allowed_mentions": {"parse": []}}, {"User-Agent": AGENTE_DISCORD}))


def notifica(msg: str) -> list[str]:
    """Manda il messaggio su tutti i canali accesi, insieme. Restituisce quelli dove è arrivato."""
    canali, arrivati = conf_canali(), []

    def prova(nome, invia):
        if invia(msg):
            arrivati.append(nome)
    fili = [threading.Thread(target=prova, args=c, daemon=True) for c in (("telegram", telegram), ("discord", discord)) if canali[c[0]]["acceso"]]
    for f in fili:
        f.start()
    for f in fili:
        f.join()
    return sorted(arrivati, reverse=True)


# --------------------------------------------------------------------------- accesso automatico (facoltativo)

def _dpapi(dati: bytes, cifra: bool) -> bytes:
    """Cifratura di Windows: si riapre solo con questo utente su questo PC."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("n", wintypes.DWORD), ("p", ctypes.POINTER(ctypes.c_char))]
    dentro, extra, fuori = Blob(len(dati), ctypes.create_string_buffer(dati, len(dati))), Blob(9, ctypes.create_string_buffer(b"PELLAZBOT", 9)), Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    f = crypt.CryptProtectData if cifra else crypt.CryptUnprotectData
    if not f(ctypes.byref(dentro), None, ctypes.byref(extra), None, None, 1, ctypes.byref(fuori)):
        raise OSError(ctypes.get_last_error(), "cifratura di Windows non riuscita")
    try:
        return ctypes.string_at(fuori.p, fuori.n)
    finally:
        k = ctypes.WinDLL("kernel32")
        k.LocalFree.argtypes = [ctypes.c_void_p]
        k.LocalFree(ctypes.cast(fuori.p, ctypes.c_void_p))


def segreto_salvato(nome: str) -> bool:
    return (DATI / nome).exists()


def salva_segreto(nome: str, testo: str) -> None:
    DATI.mkdir(exist_ok=True)
    (DATI / nome).write_bytes(_dpapi(testo.encode(), True))


def leggi_segreto(nome: str) -> str:
    return _dpapi((DATI / nome).read_bytes(), False).decode()


def password_salvata() -> bool:
    return segreto_salvato("accesso.bin")


def salva_password(testo: str) -> None:
    salva_segreto("accesso.bin", testo)


def dubbio_password(valore: bool) -> None:
    """Dopo un nuovo accesso la password salvata potrebbe essere di un altro account: non si usa finché non lo dici tu."""
    with SERRATURA:
        conf = leggi()
        if bool(conf.get("password_dubbia")) != valore:
            conf["password_dubbia"] = valore
            salva(conf)


def dimentica_password() -> None:
    (DATI / "accesso.bin").unlink(missing_ok=True)


def finestra_password(titolo: str = "Password del tuo account Amazon", spiega: str = "Resta cifrata su questo PC e viene usata solo\nquando Amazon la richiede.",
                      nome: str = "accesso.bin") -> None:
    """Finestra di Windows per scrivere una password o una chiave: non passa dall'HUD né dal registro."""
    import tkinter as tk
    r = tk.Tk()
    r.title("PELLAZBOT")
    r.configure(padx=22, pady=18)
    r.attributes("-topmost", True)
    r.resizable(False, False)
    tk.Label(r, text=titolo, font=("Bahnschrift", 13)).pack(anchor="w")
    tk.Label(r, text=spiega, justify="left", font=("Bahnschrift", 10)).pack(anchor="w", pady=(2, 10))
    campo = tk.Entry(r, show="•", width=34, font=("Segoe UI", 12))
    campo.pack()
    chiaro = tk.BooleanVar(r, False)
    tk.Checkbutton(r, text="Mostra quello che scrivo", variable=chiaro, command=lambda: campo.configure(show="" if chiaro.get() else "•"), font=("Bahnschrift", 10)).pack(anchor="w", pady=(6, 0))

    def ok(*_):
        if campo.get().strip():
            salva_segreto(nome, campo.get() if nome == "accesso.bin" else campo.get().strip())
            r.destroy()
    riga = tk.Frame(r)
    riga.pack(anchor="e", pady=(14, 0))
    tk.Button(riga, text="Annulla", command=r.destroy, width=10).pack(side="left", padx=6)
    tk.Button(riga, text="Salva", command=ok, width=10).pack(side="left")
    r.bind("<Return>", ok)
    r.bind("<Escape>", lambda _: r.destroy())
    r.after(150, lambda: (r.lift(), campo.focus_force()))
    r.mainloop()


# --------------------------------------------------------------------------- lettura e regole

def prezzo(testo: str | None) -> float | None:
    """'1.299,00€' → 1299.0. Anche all'inglese, 1,299.00: Amazon.de e .nl si possono usare in quella lingua."""
    m = re.search(r"(?<![\d.,])(?:(\d{1,3}(?:[.\s]\d{3})+,\d{2}|\d+,\d{2})|(\d{1,3}(?:,\d{3})+\.\d{2}|\d+\.\d{2}))(?![\d]|[.,]\d)", testo or "")
    if not m:
        return None
    return float(re.sub(r"[.\s]", "", m.group(1)).replace(",", ".") if m.group(1) else m.group(2).replace(",", ""))


TOTALE = (r"Totale\s+(?:dell['’]\s*)?ordine|\bGesamt(?:summe|betrag)|\bBestellsumme|\bMontant\s+total|\bTotal\s+de\s+(?:la|votre)\s+commande"
          r"|\bImporte\s+total|\bTotal\s+del\s+pedido|\bTotaalbedrag|\bBesteltotaal|\bTotaal\s+(?:van\s+)?(?:je\s+|de\s+)?bestelling|\bOrder\s+total|\bGrand\s+total")


_CAMBIO: dict = {}


def cambio() -> float | None:
    """Sterline per un euro, dalla Banca Centrale Europea. Niente se manca da più di una settimana: allora non si compra."""
    f, ora = DATI / "cambio.json", time.time()
    if not _CAMBIO:
        try:
            letto = json.loads(f.read_text(encoding="utf-8"))
            _CAMBIO.update(valore=float(letto["valore"]), ora=float(letto["ora"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if ora - _CAMBIO.get("ora", 0) > 43200 and ora - _CAMBIO.get("provato", 0) > 600:
        _CAMBIO["provato"] = ora
        try:
            with urllib.request.urlopen(CAMBIO, timeout=8) as r:
                v = float(re.search(r"currency='GBP' rate='([\d.]+)'", r.read(200000).decode()).group(1))
            if .5 < v < 1.5:
                _CAMBIO.update(valore=v, ora=ora)
                DATI.mkdir(exist_ok=True)
                f.write_text(json.dumps({"valore": v, "ora": ora}), encoding="utf-8")
        except (OSError, ValueError, AttributeError) as e:
            registra(f"Cambio della sterlina non letto: {type(e).__name__}.")
    return _CAMBIO["valore"] if ora - _CAMBIO.get("ora", 0) < 7 * 86400 else None


def in_euro(v: float | None, intorno: str, inglese: bool = False) -> float | None:
    """Converte se accanto al numero ci sono le sterline o, sul sito inglese, se non c'è scritto che sono euro. Arrotonda in su."""
    if v is None or not (re.search("£|GBP", intorno) or inglese and not re.search("€|EUR", intorno)):
        return v
    c = cambio()
    return math.ceil(v / c * 100 - 1e-6) / 100 if c else None


def totale_ordine(testo: str, inglese: bool = False) -> float | None:
    """Totale scritto alla cassa. Se ne trova di diversi tiene il più alto."""
    trovati = re.findall(rf"(?:{TOTALE})([^\d]{{0,40}})(\d[\d.,\u00a0\u202f]*[.,]\d{{2}})(?!\d)( ?.{{0,3}})", testo, re.I)
    valori = [in_euro(prezzo(n), prima + dopo, inglese) for prima, n, dopo in trovati if prezzo(n) is not None]
    return max(valori) if valori and None not in valori else None


def paese(x: str) -> str:
    """«de» per B0XXXXXXXX.de, vuoto per Amazon.it."""
    return x.partition(".")[2]


def dominio(x: str) -> str:
    return {"": "it", "uk": "co.uk"}.get(paese(x), paese(x))


def base(x: str) -> str:
    """Il sito di un prodotto o di una lista."""
    return SITI[paese(x)] if paese(x) else BASE


def sito(x: str) -> str:
    return f"Amazon.{dominio(x)}"


def indirizzo(x: str) -> str:
    return f"https://www.amazon.{dominio(x)}/dp/{x.partition('.')[0]}"


def con_paese(x: str, link: str) -> str | None:
    """Aggiunge al codice il paese del link. Niente se è un Amazon che non conosco: non va scambiato per quello italiano."""
    m = re.match(r"(?:https?://)?(?:[a-z0-9-]+\.)*amazon\.([a-z.]+)(?=[/:?#]|$)", link, re.I)
    dove = m.group(1).lower() if m else "it"
    dove = {"co.uk": "uk", "uk": ""}.get(dove, dove)
    return x if dove == "it" else f"{x}.{dove}" if dove in SITI else None


def codice(link: str) -> str | None:
    link = link.strip()
    m = re.search(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?![A-Z0-9])", link, re.I) or \
        re.fullmatch(r"([A-Z0-9]{10})", link, re.I)
    return con_paese(m.group(1).upper(), link) if m else None


def codice_elenco(link: str) -> str | None:
    """Il codice di una Lista dei desideri."""
    m = re.search(r"/(?:hz|gp)/(?:registry/)?wishlist/(?:ls/|genericItemsPage/)?([A-Z0-9]{10,16})(?![A-Z0-9])", link.strip(), re.I)
    return con_paese(m.group(1).upper(), link.strip()) if m else None


def euro(v: float) -> str:
    return f"{v:.2f} €".replace(".", ",")


LEGGI_PAGINA = """() => {
  const vis = e => !!e && e.getClientRects().length > 0;
  const testo = e => e ? (e.innerText || '').trim().replace(/\\s+/g, ' ') : '';
  const q = (s, r) => (r || document).querySelector(s);
  const subito = [...document.querySelectorAll('#buy-now-button')].find(vis);
  const compra = subito || [...document.querySelectorAll('#add-to-cart-button')].find(vis);
  const box = (compra && compra.closest('.a-accordion-active')) || q('#buybox') || q('#desktop_buybox') || document;
  const prezzoEl = q('#corePrice_feature_div .a-offscreen', box) || q('.priceToPay', box)
                || q('#corePrice_feature_div .a-offscreen') || q('#corePriceDisplay_desktop_feature_div .priceToPay');
  const terzo = q('#sellerProfileTriggerId', box);
  const venditore = q('#merchantInfoFeature_feature_div', box) || q('#merchant-info', box);
  const conto = q('#nav-link-accountList');
  return {
    titolo: testo(q('#productTitle')).slice(0, 120),
    asin: (q('#ASIN') || {}).value || '',
    compra: !!compra,
    subito: !!subito,  // falso: c'è solo «Aggiungi al carrello»
    altreOfferte: vis(q('#buybox-see-all-buying-choices')),
    usato: !!(compra && compra.closest('#usedBuySection, #usedOnlyBuybox, #usedAccordionRow')) || vis(q('#usedOnlyBuybox')),
    abbonamento: !!(compra && compra.closest('#snsAccordionRowMiddle')),
    prezzo: prezzoEl ? (prezzoEl.textContent || '').replace(/\\s*,\\s*/g, ',') : '',
    terzo: testo(terzo),
    venditore: testo(venditore),
    testoBox: testo(q('#buybox') || q('#desktop_buybox')).slice(0, 3000),
    disponibilita: testo(q('#availability')).slice(0, 100),
    foto: (q('#landingImage') || {}).src || '',
    ospite: !!conto && /accedi|anmelden|identif[ií]|inloggen|sign in/i.test(testo(conto)),
  };
}"""


def venditore_ok(p: dict, pag: dict) -> bool:
    regola = p.get("venditori", "amazon")
    if regola == "qualsiasi":
        return True
    nomi = ["amazon"] if regola == "amazon" else [v.lower() for v in regola]
    if not pag["terzo"]:  # i venditori terzi hanno sempre il collegamento al profilo, Amazon no
        return "amazon" in nomi and bool(re.search(r"\bAmazon\b", pag["venditore"]))
    # un nome può contenere virgole («AGI TECHNOLOGY CO., LTD.»): allora occupa più voci di seguito
    parti = [x.strip() for x in pag["terzo"].lower().split(",") if x.strip()]
    return bool(parti) and parti != ["amazon"] and any(nomi[i:i + len(parti)] == parti for i in range(len(nomi)))


PREORDINE = (r"\bPreordina|\bPrenota ora|\bpreordine|\bvorbestell|\bpr[ée]-?command|\bres[eé]rva(?:r|lo)?\b|\bpreventa|\breserveer"
             r"|\bvooruitbestel|\bpre-?order")


NON_SPEDITO = re.compile(r"non può essere (?:spedito|consegnato)|kann nicht an .{0,60}(?:versendet|geliefert) werden|ne peut pas être (?:expédié|livré)"
                         r"|no se puede (?:enviar|entregar)|kan niet (?:worden )?(?:verzonden|bezorgd|geleverd)|cannot be (?:shipped|delivered|dispatched)", re.I)


def valuta(p: dict, pag: dict) -> tuple[bool, str]:
    """(si può comprare, motivo)"""
    if not pag["compra"]:
        if NON_SPEDITO.search(pag["disponibilita"] + " " + pag["testoBox"]):
            return False, "non viene spedito al tuo indirizzo"
        if pag["altreOfferte"]:
            return False, "solo altre offerte, da vedere a mano"
        return False, "non disponibile" + (": Amazon.nl consegna solo in Olanda e Belgio" if paese(p["asin"]) == "nl" else "")
    if pag["asin"] and pag["asin"].upper() != p["asin"].partition(".")[0]:
        return False, f"Amazon mostra un altro articolo ({pag['asin']})"
    if pag["usato"]:
        return False, "disponibile solo usato"
    if pag["abbonamento"]:
        return False, "selezionato «Iscriviti e Risparmia», non l'acquisto singolo"
    if re.search(PREORDINE, pag["testoBox"], re.I):
        return False, "è un preordine"
    if re.search(r"1[- ]?(?:Click|clic|Kli[ck]k?)\b|un clic\b", pag["testoBox"], re.I):
        return False, "sull'account è attivo 1-Click: disattivalo, altrimenti non posso controllare il totale"
    v = prezzo(pag["prezzo"])
    if v is None:
        return False, "non conosco il cambio della sterlina" if pag.get("senza_cambio") else "prezzo non leggibile"
    if p.get("calo") and not p["prezzo_max"]:
        return False, "aspetto un prezzo di riferimento dal venditore scelto"
    if v > p["prezzo_max"]:
        return False, f"disponibile a {euro(v)}, sopra il massimo di {euro(p['prezzo_max'])}"
    if not venditore_ok(p, pag):
        return False, f"venditore non ammesso: {pag['terzo'] or pag['venditore'] or 'sconosciuto'}"
    return True, f"disponibile a {euro(v)}"


def fissa_massimo(p: dict, pag: dict) -> bool:
    """Prodotto aggiunto con «cala di almeno N%»: il primo prezzo visto dal venditore giusto diventa il riferimento."""
    v = prezzo(pag["prezzo"])
    if not p.get("calo") or p["prezzo_max"] or not pag["compra"] or not v or pag["usato"] or pag["abbonamento"] \
            or pag["asin"] and pag["asin"].upper() != p["asin"].partition(".")[0] or not venditore_ok(p, pag):
        return False
    p["base"], p["prezzo_max"] = v, round(v * (1 - p["calo"] / 100), 2)
    return True


def senza_prezzo(p: dict) -> bool:
    """Articolo di una lista «un prezzo per ogni articolo» a cui manca ancora il massimo: non lo compro e non apro la sua pagina."""
    return not p["prezzo_max"] and not p.get("calo")


def limite_cassa(p: dict) -> float:
    return p["prezzo_max"] * p.get("quantita", 1) + p.get("spedizione_max", 0)


ORDINATI = ("acquistato", "da_verificare", "non_pagato", "in_corso")


def speso(conf: dict) -> float:
    """Ordini fatti, compresi quelli da verificare e quelli precedenti di un prodotto riattivato."""
    return sum(p.get("gia_speso", 0) + ((p.get("totale") or 0) if p["stato"] in ORDINATI else 0) for p in conf["prodotti"])


def elenco_di(conf: dict, p: dict) -> dict | None:
    return next((e for e in conf.get("elenchi", []) if e["id"] == p.get("elenco")), None)


def completata(e: dict | None) -> bool:
    """Vero se dalla lista sono già partiti tutti gli acquisti permessi."""
    return bool(e and e.get("acquisti_max")) and e.get("ordini", 0) >= e["acquisti_max"]


def lista_chiusa(conf: dict, p: dict) -> bool:
    """La sua lista ha raggiunto il limite di acquisti. Un articolo iniziato, con pezzi ancora da prendere, si completa lo stesso."""
    return completata(elenco_di(conf, p)) and not p.get("presi")


def mancanti(p: dict) -> int:
    if p.get("senza_fine"):   # «finché ce n'è»: sempre altri cinque, si ferma alla spesa massima
        return PEZZI_ORDINE
    return max(0, p.get("quantita", 1) - p.get("presi", 0))


def riattiva(p: dict) -> None:
    """Permette un nuovo ordine. Quelli già fatti continuano a contare nella spesa massima."""
    if p["stato"] in ORDINATI:
        p.pop("presi", None)  # si riparte da tutti i pezzi
        p["gia_speso"] = round(p.get("gia_speso", 0) + (p.get("totale") or 0), 2)
    p["totale"], p["stato"], p["nota"] = 0, "attivo", ""
    p.pop("di_passaggio", None)


# --------------------------------------------------------------------------- browser

def blocco(page) -> str:
    """Cosa richiede il tuo intervento: 'captcha', 'accesso' o niente."""
    url = page.url
    if "validateCaptcha" in url or "/ap/cvf" in url or page.locator(
            "form[action*='validateCaptcha'], #captchacharacters, #auth-captcha-image").count():
        return "captcha"
    if "/ap/" in url or "/ax/claim" in url or page.locator("#ap_email:visible, #ap_password:visible, #auth-mfa-otpcode:visible").count():
        return "accesso"
    return ""


class ServeUtente(Exception):
    """Amazon chiede qualcosa che puoi fare solo tu."""

    def __init__(self, cosa: str):
        super().__init__("Amazon chiede " + ("un CAPTCHA o una verifica" if cosa == "captcha" else "la password (o un codice)"))


class ServeFinestra(ServeUtente):
    """Hai scelto di vedere gli acquisti: il prodotto va riaperto in una finestra normale."""

    def __init__(self):
        Exception.__init__(self, "Acquisto in una finestra visibile")


class ServeDogana(ServeUtente):
    """Amazon.co.uk vuole un documento per la dogana: lo scrivi tu, e Amazon lo ricorda per gli ordini dopo."""

    def __init__(self):
        Exception.__init__(self, "Amazon chiede il codice fiscale per la dogana")


def resta_connesso(page) -> None:
    try:
        c = page.locator("input[name='rememberMe']").first
        if c.count() and not c.is_checked():
            c.check(timeout=2000, force=True)
    except PWError:
        pass


PASSWORD_ERRATA = threading.Event()  # un tentativo sbagliato basta: non insiste, per non far bloccare l'account
RISPOSTA = {"detto": ""}             # cosa ha scritto Amazon rifiutando la password
ACCESSI_INCERTI = []                 # tentativi senza una risposta chiara: dopo due mi fermo lo stesso


def accedi_da_solo(page) -> bool:
    """Scrive la password salvata, solo nella pagina di accesso di uno dei sei Amazon. CAPTCHA e codici restano a te."""
    veri, qui = [urllib.parse.urlsplit(x)[:2] for x in (BASE, *SITI.values())], urllib.parse.urlsplit(page.url)
    if not password_salvata() or PASSWORD_ERRATA.is_set() or qui[:2] not in veri or not qui.path.startswith("/ap/signin"):
        return False
    if leggi().get("password_dubbia"):
        registra("Accesso automatico in attesa: hai fatto un nuovo accesso ad Amazon, dimmi nell'HUD se la password salvata è ancora giusta.")
        return False
    try:
        campo = page.locator("#ap_password:visible").first
        if not campo.count() or page.locator("#ap_email:visible").count():
            return False
        resta_connesso(page)
        riquadro = page.locator("#auth-error-message-box:visible").first
        prima, risposta = riquadro.count(), threading.Event()   # un riquadro già presente prima della risposta non parla di questa password
        page.on("framenavigated", lambda f: risposta.set() if f == page.main_frame else None)
        campo.fill(_dpapi((DATI / "accesso.bin").read_bytes(), False).decode(), timeout=5000)
        page.locator("#signInSubmit").first.click(timeout=5000, no_wait_after=True)
        fine = time.time() + 15
        while time.time() < fine:
            page.wait_for_timeout(500)
            if not blocco(page):
                ACCESSI_INCERTI.clear()
                registra("Amazon ha chiesto la password: accesso automatico riuscito.")
                return True
            if (risposta.is_set() or not prima) and riquadro.count():
                detto = re.sub(r"\S+@\S+", "…", " ".join(riquadro.inner_text(timeout=1000).split()))[:160]
                RISPOSTA["detto"] = detto
                PASSWORD_ERRATA.set()
                registra(f"Accesso automatico non riuscito: password salvata sbagliata? Non riprovo finché non la salvi di nuovo. Amazon dice: {detto}")
                return False
        if page.locator("#ap_password:visible").count():
            ACCESSI_INCERTI.append(1)
            if len(ACCESSI_INCERTI) > 1:
                PASSWORD_ERRATA.set()
        registra("Accesso automatico non riuscito: Amazon non ha risposto in tempo, o vuole un codice."
                 + (" Non riprovo finché non salvi di nuovo la password." if PASSWORD_ERRATA.is_set() else ""))
    except (PWError, OSError) as e:
        registra(f"Accesso automatico non riuscito: {type(e).__name__}")
    return False


def pagina_verifica(x: str = "") -> str:
    """La pagina di accesso di Amazon che richiede la password anche se sei già collegato."""
    casa, spazio = SITI.get(x, BASE), "http://specs.openid.net/auth/2.0"
    chi = {"openid.identity": spazio + "/identifier_select", "openid.claimed_id": spazio + "/identifier_select", "openid.ns": spazio}
    return casa + "/ap/signin?" + urllib.parse.urlencode({"openid.pape.max_auth_age": "0", "openid.return_to": casa + "/gp/css/homepage.html", "openid.mode": "checkid_setup",
                                                          "openid.assoc_handle": {"": "it", "uk": "gb"}.get(x, x) + "flex", **chi})


def prova_password(x: str = "") -> tuple[str, str]:
    """Prova una volta la password salvata su Amazon, senza comprare niente. Restituisce giusta | sbagliata | incerta, e la spiegazione."""
    with sync_playwright() as pw:
        ctx = apri_browser(pw)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(pagina_verifica(x), wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            cosa = blocco(page)
            if cosa == "captcha":
                return "incerta", "Amazon chiede un CAPTCHA o una verifica: premi Accedi qui sopra e completala tu."
            if not cosa:
                return "incerta", "Amazon non ha richiesto la password, quindi non ho potuto provarla."
            if not page.locator("#ap_password:visible").count() or page.locator("#ap_email:visible").count():
                return "incerta", "Amazon non mostra il campo della password: chiede l'email o la passkey. Premi Accedi qui sopra ed entra con la password."
            if accedi_da_solo(page):
                return "giusta", "Password giusta: Amazon l'ha accettata."
            if RISPOSTA["detto"] and PASSWORD_ERRATA.is_set():
                return "sbagliata", f"Password non accettata. Amazon dice: «{RISPOSTA['detto']}»"
            if blocco(page) == "accesso" and not page.locator("#ap_password:visible").count():
                return "giusta", "Password accettata, ma Amazon chiede anche un codice o un'altra conferma: quella resta a te."
            return "incerta", "Amazon non ha dato una risposta chiara: riprova tra qualche minuto."
        finally:
            ctx.close()


def attendi_utente(page, visibile: bool) -> None:
    """Prova l'accesso automatico; poi, con la finestra aperta, aspetta che completi tu la richiesta. Altrimenti si ferma."""
    if blocco(page) == "accesso" and accedi_da_solo(page):
        return
    cosa, fine = blocco(page), time.time() + ATTESA_UTENTE
    if not cosa:
        return
    if visibile:
        resta_connesso(page)
    prima = STATO["fase"]
    STATO["fase"] = "password"
    while visibile and time.time() < fine and not FERMA.is_set():
        page.wait_for_timeout(1000)
        if not blocco(page):
            STATO["fase"] = prima
            return
    raise ServeUtente(cosa)


def leggi_pagina(page, asin: str) -> dict:
    """La pagina del prodotto, col prezzo sempre in euro."""
    pag = page.evaluate(LEGGI_PAGINA)
    letto = prezzo(pag["prezzo"])
    v = in_euro(letto, pag["prezzo"], paese(asin) == "uk")
    if v != letto:
        pag["prezzo"], pag["senza_cambio"] = euro(v) if v else "", v is None
    return pag


def apri_prodotto(page, asin: str, visibile: bool = False) -> dict:
    r = page.goto(f"{base(asin)}/dp/{asin.partition('.')[0]}", wait_until="domcontentloaded", timeout=45000)
    if blocco(page):
        attendi_utente(page, visibile)
        r = page.goto(f"{base(asin)}/dp/{asin.partition('.')[0]}", wait_until="domcontentloaded", timeout=45000)
    if r and r.status == 404:
        raise LookupError("prodotto inesistente")
    if r and r.status >= 400:
        raise RuntimeError(f"Amazon risponde con errore {r.status}")
    try:
        page.wait_for_selector("#productTitle", timeout=10000)
    except PWError:
        raise RuntimeError("pagina del prodotto non riconosciuta") from None
    try:  # con gli stili caricati si distingue ciò che è nascosto (per esempio l'offerta usata)
        page.wait_for_function("() => [...document.querySelectorAll('link[rel=stylesheet]')].every(l => l.sheet)", timeout=3000)
    except PWError:
        pass
    page.wait_for_timeout(100)
    return leggi_pagina(page, asin)


LEGGI_LISTA = """async massimo => {
  const blocco = d => ({fine: !!d.querySelector('#endOfListMarker'), altro: [...d.querySelectorAll('input[name=showMoreUrl]')].map(x => x.value).pop() || '',
    articoli: [...d.querySelectorAll('li[data-itemid]')].map(li => {
      const m = (li.dataset.repositionActionParams || '').match(/ASIN:([A-Z0-9]{10})/), t = li.querySelector('[id^=itemName_]'), f = li.querySelector('img'), s = li.querySelector('[id^=itemPrice_]');
      return {asin: m ? m[1] : '', prezzo: li.dataset.price || '', scritto: s ? s.textContent.slice(0, 40) : '', nome: t ? t.textContent.trim() : '', foto: f ? f.src : ''};
    }).filter(x => x.asin)});
  const nome = document.querySelector('#profile-list-name'), articoli = [];
  let b = blocco(document);
  articoli.push(...b.articoli);
  // le liste lunghe arrivano a blocchi: chiedo i successivi all'indirizzo che userebbe la pagina scorrendo
  while (!b.fine && b.altro.startsWith('/hz/wishlist/') && articoli.length < massimo) {
    try {
      const r = await fetch(b.altro, {signal: AbortSignal.timeout(10000)});
      if (!r.ok) break;
      b = blocco(new DOMParser().parseFromString(await r.text(), 'text/html'));
    } catch { break; }
    if (!b.articoli.length) break;
    articoli.push(...b.articoli);
  }
  return {nome: nome ? nome.textContent.trim() : '', riconosciuta: !!document.querySelector('#g-items'), fine: b.fine, articoli};
}"""


def leggi_elenco(page, codice_lista: str) -> dict:
    """Nome e articoli di una lista condivisa. `completa` è falso se Amazon non l'ha mostrata tutta."""
    r = page.goto(f"{base(codice_lista)}/hz/wishlist/ls/{codice_lista.partition('.')[0]}", wait_until="domcontentloaded", timeout=45000)
    if blocco(page):
        raise RuntimeError("Amazon chiede una verifica per leggere la lista")
    if r and r.status in (403, 404):
        raise LookupError("lista non trovata: controlla che sia condivisa")
    if r and r.status >= 400:
        raise RuntimeError(f"Amazon risponde con errore {r.status}")
    d = page.evaluate(LEGGI_LISTA, MAX_ARTICOLI)
    if not d["riconosciuta"]:
        raise LookupError("lista vuota o non condivisa")
    articoli, dove = {}, paese(codice_lista)
    for x in d["articoli"][:MAX_ARTICOLI]:
        x["asin"] += f".{dove}" if dove else ""
        ok = re.fullmatch(r"\d+(\.\d+)?", x["prezzo"])  # senza offerta non c'è un numero
        # senza il cambio lascio il numero com'è: al più apro una pagina in più, ed è la pagina a decidere
        v = float(x["prezzo"]) if ok and float(x["prezzo"]) > 0 else None
        articoli.setdefault(x["asin"], {**x, "prezzo": in_euro(v, x["scritto"]) or v})
    return {"nome": d["nome"][:80], "articoli": articoli, "completa": d["fine"] and len(d["articoli"]) <= MAX_ARTICOLI}


PULSANTI_ORDINE = ("#turbo-checkout-pyo-button, #submitOrderButtonId input, input[name='placeYourOrder1'], "
                   "#placeYourOrder input, #placeOrder, [data-testid='SPC_selectPlaceOrder']")
# Riserva: il testo esatto del pulsante, ma solo dentro le pagine della cassa
TESTO_ORDINE = re.compile(r"^\s*(acquista ora|ordina ora|invia (?:l['’])?ordine|effettua (?:l['’])?ordine|conferma (?:l['’])?ordine"
                         r"|jetzt kaufen|(?:jetzt )?(?:zahlungspflichtig|kostenpflichtig) bestellen|acheter(?: maintenant)?|passer (?:la|votre) commande"
                         r"|comprar (?:ya|ahora)|(?:realizar|confirmar) (?:el |tu )?pedido|nu kopen|(?:je )?bestelling plaatsen|nu bestellen|buy now|place (?:your )?order(?: and pay)?)\s*$", re.I)
INDIRIZZO_CASSA = re.compile(r"^https?://[^/]+/(?:[^?]*/)?(?:checkout|gp/buy)/", re.I)
CONFERMATO = re.compile(r"ordine (?:è stato )?(?:effettuato|ricevuto|confermato)|grazie[, ]+(?:il tuo|per il tuo) ordine", re.I)
# Nelle altre lingue solo all'inizio di una riga: le note legali della cassa dicono «quando la tua bestellung sarà confermata…»
CONFERMATO_ESTERO = re.compile(
    r"^\W*(?:(?:vielen )?dank[e,! ]+(?:für )?(?:deine|ihre) bestellung|(?:deine |ihre )?bestellung (?:wurde )?(?:aufgegeben|bestätigt)"
    r"|merci[,! ]+(?:pour )?votre commande|(?:votre )?commande (?:a été )?(?:passée|confirmée|enregistrée)"
    r"|gracias[,! ]+(?:por )?(?:tu|su) pedido|(?:tu |su )?pedido (?:ha sido )?(?:realizado|confirmado)"
    r"|bedankt[,! ]+(?:voor )?(?:je|uw) bestelling|(?:je |uw )?bestelling (?:is )?(?:geplaatst|bevestigd)"
    r"|thank you[,! ]+(?:for )?your order|(?:your )?order (?:has been )?(?:placed|confirmed))\b.{0,40}$", re.I | re.M)


def pulsante_ordine(page):
    """(riquadro, pulsante) della cassa, che può stare nella pagina o in una finestrella interna."""
    for fr in page.frames:
        try:
            b = fr.locator(PULSANTI_ORDINE).locator("visible=true").first
            if b.count():
                return fr, b
            if INDIRIZZO_CASSA.search(fr.url):
                b = fr.get_by_role("button", name=TESTO_ORDINE).locator("visible=true").first
                if b.count():
                    return fr, b
        except PWError:
            continue
    return None, None


def rifiuta_prime(page) -> bool:
    """Pubblicità di Prime prima della cassa: preme solo «No grazie…», mai l'iscrizione."""
    for fr in page.frames:
        try:
            if INDIRIZZO_CASSA.search(fr.url):
                no = fr.get_by_text(re.compile(r"^\s*(?:No,? (?:grazie|gracias|thanks|thank you)|Nein,? danke|Non,? merci|Nee,? (?:bedankt|dank je|dank u))\b", re.I)).locator("visible=true").first
                if no.count():
                    no.click(timeout=5000)
                    return True
        except PWError:
            continue
    return False


def dogana(page) -> bool:
    """La pagina «Add ID for customs clearance», tra il prodotto e la cassa."""
    return urllib.parse.urlsplit(page.url).path.rstrip("/").endswith("/kyc")


def dogana_salvata(page) -> bool:
    """Se Amazon ha già il tuo documento ed è quello scelto, prosegue. Non scrive niente e non salta la richiesta."""
    try:
        scelto = page.evaluate("""() => { const r = document.querySelector('input[type=radio]:checked'); if (!r) return '';
          const l = r.closest('label') || (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)); return l ? l.innerText.trim() : ''; }""")
        b = page.locator("#kyc-xborder-continue-button input:not([disabled])").locator("visible=true").first
        if not scelto or re.search(r"add a new|new id|skip|nuovo|salta", scelto, re.I) or not b.count():
            return False
        b.click(timeout=5000)
        page.wait_for_url(lambda u: "/kyc" not in u, wait_until="commit", timeout=10000)
        return True
    except PWError:
        return False


def attendi_dogana(page, visibile: bool, avvisami: bool) -> None:
    if not visibile:
        raise ServeDogana
    registra("Amazon chiede il codice fiscale per la dogana: aspetto che lo scrivi nella finestra.")
    if avvisami:
        notifica(f"🛃 PELLAZBOT\nAmazon chiede il codice fiscale per la dogana. Scrivilo nella finestra aperta sul PC entro {ATTESA_UTENTE // 60} minuti: poi continuo da solo.")
    prima, fine, STATO["fase"] = STATO["fase"], time.time() + ATTESA_UTENTE, "dogana"
    while time.time() < fine and not FERMA.is_set():
        page.wait_for_timeout(500)
        if not dogana(page):
            STATO["fase"] = prima
            return
    raise ServeDogana


STRUTTURA = """() => {
  const vis = e => e.getClientRects().length > 0;
  const t = s => (s || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
  return {
    titolo: t(document.title),
    titoli: [...document.querySelectorAll('h1,h2')].filter(vis).slice(0, 8).map(e => t(e.innerText)),
    pulsanti: [...document.querySelectorAll('button,input[type=submit],input[type=button],[role=button],a[class*=button],[class*=button] a')].filter(vis).slice(0, 40)
      .map(e => [e.tagName, e.id, e.name || '', e.dataset.testid || '', t(e.value || e.innerText || e.getAttribute('aria-label')),
                 (e.closest('[id]:not(input):not(button)') || {}).id || '']),
    totali: ((document.body || {}).innerText || '').match(/[^\\n]*total[^\\n]*\\n?[^\\n]*/gi)?.slice(0, 8).map(t) || [],
  }; }"""


def diagnosi(page) -> None:
    """Salva in dati/ foto e struttura della cassa, per capire perché mi sono fermato. Resta tutto sul PC."""
    righe = []
    for fr in page.frames:
        try:
            righe.append({"indirizzo": fr.url.split("?")[0], **fr.evaluate(STRUTTURA)})
        except PWError:
            continue
    try:
        (DATI / "ultima_cassa.json").write_text(json.dumps(righe, ensure_ascii=False, indent=1), encoding="utf-8")
        page.screenshot(path=str(DATI / "ultima_cassa.png"), full_page=True, timeout=15000)
    except (OSError, PWError) as e:
        registra(f"Diagnosi incompleta: {type(e).__name__}")


PAGINA_PRODOTTO = re.compile(r"/(?:dp|gp/product)/", re.I)  # lì il testo non conta: una recensione può dire «ordine ricevuto»


def totale_stabile(fr, inglese: bool = False) -> float | None:
    """Totale alla cassa, letto uguale per cinque volte di fila (0,6 secondi): può cambiare quando si aggiunge la spedizione."""
    fine, prima, uguali = time.time() + 4, None, 0
    while time.time() < fine:
        tot = totale_ordine(fr.locator("body").inner_text(), inglese)
        uguali = uguali + 1 if tot is not None and tot == prima else 1
        if tot is not None and uguali >= 5:
            return tot
        prima = tot
        fr.wait_for_timeout(150)
    return None


RIFIUTATO = re.compile(r"ha rifiutato il pagamento|pagamento è stato rifiutato|zahlung (?:wurde )?abgelehnt|paiement (?:a été )?refusé"
                       r"|pago (?:ha sido )?rechazado|betaling (?:is )?(?:geweigerd|afgewezen)|payment (?:was |has been )?declined", re.I)


def rifiutato(page) -> bool:
    """La banca ha detto no: l'ordine esiste ma non è pagato."""
    if "/revisepayments" in page.url:
        return True
    if PAGINA_PRODOTTO.search(page.url):
        return False
    try:
        return bool(RIFIUTATO.search(page.locator("body").inner_text(timeout=2000)))
    except PWError:
        return False


def doppione(page) -> bool:
    """Amazon: «Questo è un ordine in sospeso. Vuoi effettuare nuovamente lo stesso ordine?»"""
    return "/duplicateorder" in page.url.lower()


DOPPIONE = ("Amazon segnala che hai già un ordine recente uguale a questo: non ne faccio un secondo. "
            "Controlla «I miei ordini» e annulla quello che non ti serve.")


def confermato(page) -> bool:
    if "/thankyou" in page.url:
        return True
    for fr in page.frames:
        try:
            if PAGINA_PRODOTTO.search(fr.url):
                continue
            testo = "" if "/thankyou" in fr.url else fr.locator("body").inner_text(timeout=2000)
            if not testo and "/thankyou" in fr.url or CONFERMATO.search(testo) or CONFERMATO_ESTERO.search(testo):
                return True
        except PWError:
            continue
    return False


BANCA = re.compile(r"cardinal(?:trusted|commerce)|3-?d-?s(?:ecure)?\b|\bacs\b|challenge", re.I)
NEGATO = re.compile(r"\b403\b.{0,20}(?:error|forbidden)|request could not be satisfied|access denied", re.I | re.S)


def banca(page) -> str:
    """Dopo l'ordine può aprirsi la verifica della carta: 'verifica', 'bloccata' se quella pagina dà errore, altrimenti niente."""
    nostri, trovata = {urllib.parse.urlsplit(x).netloc for x in (BASE, *SITI.values())}, ""
    for fr in page.frames:
        try:
            u = urllib.parse.urlsplit(fr.url)
            if u.scheme not in ("http", "https") or u.netloc in nostri or re.search(r"(?:^|\.)amazon\.[a-z.]+$", u.netloc):
                continue
            if fr.parent_frame:  # molti riquadri della cassa sono nascosti e non chiedono niente
                r = fr.frame_element().bounding_box()
                if not r or r["width"] < 200 or r["height"] < 200:
                    continue
            if fr.parent_frame and not BANCA.search(u.netloc + u.path):
                continue
            trovata = trovata or "verifica"
            if NEGATO.search(fr.locator("body").inner_text(timeout=1000)[:500]):
                return "bloccata"
        except PWError:
            continue
    return trovata


def imposta_quantita(page, n: int) -> int:
    """Sceglie n pezzi o, se Amazon ne offre meno, quanti ce ne sono. Restituisce quanti ne ha scelti, 0 se non ci riesce."""
    menu = page.locator("#quantity").first
    try:
        if not page.locator("#quantity").count():
            return 1  # senza menu si compra un pezzo alla volta
        offerti = [int(v) for v in menu.locator("option").evaluate_all("o => o.filter(x => !x.disabled).map(x => x.value.trim())") if v.isdigit()]
        n = max((v for v in offerti if 1 <= v <= n), default=0)
        if not n or menu.input_value() == str(n):
            return n
        page.select_option("#quantity", str(n), timeout=5000, force=True)
        page.wait_for_timeout(1500)
        return n if menu.input_value() == str(n) else 0
    except PWError:
        return 0


def nel_carrello(page) -> int | None:
    t = page.locator("#nav-cart-count").first.text_content(timeout=5000) if page.locator("#nav-cart-count").count() else ""
    return int(t) if (t or "").strip().isdigit() else None


FINITO = "Esaurito prima di arrivare alla cassa."
PAGINA_FINITO = re.compile(r"/checkout/(?:.*/)?oos(?:/|$)")   # la pagina di Amazon «Items Out of Stock», uguale in tutte le lingue
SFUMATO = re.compile(r"non (?:è|sono) più disponibil|esaurit[oiae]\b|no longer available|out of stock|nicht mehr (?:verfügbar|vorrätig)|n['’](?:est|sont) plus disponible"
                     r"|ne sont plus disponibles|en rupture de stock|ya no (?:está|están) disponible|agotad[oa]s?\b|niet (?:meer|langer) (?:beschikbaar|leverbaar)|uitverkocht", re.I)
NON_IN_VENDITA = re.compile(r"non disponibile|currently unavailable|derzeit nicht verfügbar|actuellement indisponible|no disponible|niet beschikbaar", re.I)


def sfumato(page) -> bool:
    """Amazon dice che il prodotto è finito mentre lo stavo comprando. Vale solo su pagine dove un ordine non può essere partito."""
    try:
        if PAGINA_PRODOTTO.search(page.url):
            return bool(NON_IN_VENDITA.search(page.locator("#availability, #outOfStock").first.inner_text(timeout=500)))
        percorso = urllib.parse.urlsplit(page.url).path
        if PAGINA_FINITO.search(percorso):
            return True
        return bool(re.search(r"/checkout/|/gp/buy/|/cart", percorso)) and "thankyou" not in percorso and bool(SFUMATO.search(page.locator("body").inner_text(timeout=1000)))
    except PWError:
        return False


def passa_dal_carrello(page, quantita: int, casa: str) -> str:
    """Per le pagine senza «Acquista ora». Restituisce il motivo se si ferma, altrimenti ''."""
    if nel_carrello(page) != 0:
        return ("Questa pagina si compra solo passando dal carrello, e il carrello non è vuoto (o non riesco a leggerlo): "
                "niente ordine. Svuotalo e riattiva il prodotto.")
    page.locator("#add-to-cart-button").locator("visible=true").first.click()
    page.wait_for_timeout(2500)
    page.goto(f"{casa}/gp/cart/view.html", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(1000)
    dentro = nel_carrello(page)
    if dentro == 0:
        return FINITO
    if dentro != quantita:
        return "Il carrello non contiene esattamente il prodotto richiesto: niente ordine. Controlla il carrello."
    procedi = page.locator("#sc-buy-box-ptc-button input, input[name='proceedToRetailCheckout']").locator("visible=true").first
    if not procedi.count():
        return "Non trovo il pulsante per andare alla cassa: niente ordine."
    procedi.click()
    return ""


def compra(page, conf: dict, p: dict, reale: bool, visibile: bool = False) -> str:
    """Dalla pagina del prodotto fino all'ordine. Senza `reale` si ferma alla cassa.

    Esiti: acquistato, non_pagato, doppione, da_verificare, prova_ok, riprova, sospeso, annullato."""
    def secondi() -> str:
        return f"{time.time() - partenza:.1f} secondi".replace(".", ",")

    def chiudi(stato: str, esito: str, msg: str) -> str:
        if stato == "sospeso" and not reale:
            stato = "attivo"  # era una prova: resta pronto per riprovare
        p["stato"], p["nota"] = stato, msg
        salva(conf)
        if esito == "doppione" and ordine:
            storico.togli_ordine(DATI, ordine)  # il secondo ordine non è partito
        elif ordine:
            storico.cambia_ordine(DATI, ordine, esito=esito)
        elif esito == "acquistato":
            storico.nuovo_ordine(DATI, asin=p["asin"], nome=p["nome"], foto=p.get("foto", ""), pezzi=pezzi, totale=None, secondi=None, esito=esito)
        if esito in ("acquistato", "non_pagato") or reale and (esito == "doppione" or esito == "sospeso" and not p.get("di_passaggio")):
            notifica(f"{dict(acquistato='✅', non_pagato='❌').get(esito, '⏸️')} PELLAZBOT\n{p['nome']}\n{msg}"
                     + ("\nL'ho messo in pausa." if esito == "sospeso" else "") + f"\n{indirizzo(p['asin'])}")
        if esito in ("sospeso", "da_verificare", "non_pagato") and stato != "attivo":
            diagnosi(page)
        avvisa(f"{p['nome']}\n\n{msg}")
        return esito

    def finito() -> str:
        """Sfumato prima dell'ordine: con la corsia veloce accesa resta attivo e ci riprovo, avvisando solo la prima volta."""
        if not reale or not conf.get("corsia") or p.get("di_passaggio"):
            return chiudi("sospeso", "sospeso", FINITO + " Niente ordine.")
        with SERRATURA:
            if p["stato"] == "in_corso":
                p["stato"], p["nota"] = "attivo", ""
            salva(conf)
        ora = time.time()
        TENTATI[p["asin"]] = (TENTATI.get(p["asin"], (ora,))[0], ora)
        registra(f"{p['nome'][:60]}: {FINITO} Ci riprovo appena torna.")
        if ora - AVVISATI.get(p["asin"], 0) > 1800:
            AVVISATI[p["asin"]] = ora
            testo = (f"🔁 PELLAZBOT\n{p['nome']}\nÈ tornato, ma è finito prima della cassa. Niente ordine: continuo a provare da solo.\n{indirizzo(p['asin'])}")
            threading.Thread(target=notifica, args=(testo,), daemon=True).start()   # non fa aspettare il prossimo tentativo
        return "riprova"

    def comincia() -> bool:
        """Segna l'acquisto in corso, se nel frattempo non l'hai fermato, messo in pausa o rimosso."""
        with SERRATURA:
            if (FERMA.is_set() or p["stato"] != "attivo" or not any(q is p for q in conf["prodotti"])
                    or reale and lista_chiusa(conf, p)):
                registra(f"{p['nome'][:60]}: fermato, in pausa o rimosso. Niente ordine.")
                return False
            STATO["fase"] = "acquisto"
            p["stato"] = "in_corso"  # resta così se il programma si chiude a metà: nessun secondo ordine
            p["nota"], p["totale"] = "Interrotto durante l'acquisto: controlla «I miei ordini».", 0
            salva(conf)
            return True

    partenza, ordine = time.time(), 0
    chiesti, ancora = mancanti(p), bool(p.get("senza_fine") or p.get("presi"))   # ancora: un altro ordine uguale è quello che vuoi
    if p.get("senza_fine"):
        costo = VISTO.get(p["asin"], {}).get("prezzo") or p["prezzo_max"]
        chiesti = min(chiesti, int((conf["spesa_massima_totale"] - speso(conf) + 0.001) // costo))
        if chiesti < 1:
            return chiudi("sospeso", "sospeso", f"Ho raggiunto la spesa massima totale di {euro(conf['spesa_massima_totale'])}"
                          + (f", dopo {p['presi']} pezzi" if p.get("presi") else "") + ". Per continuare alzala e riattiva il prodotto.")
    pezzi = imposta_quantita(page, chiesti) if chiesti else 0
    if not pezzi:
        return chiudi("sospeso", "sospeso", "Non riesco a scegliere la quantità: niente ordine." if chiesti else "Hai già ordinato tutti i pezzi richiesti: niente ordine.")
    if pezzi < chiesti:
        registra(f"{p['nome'][:60]}: ne servono {chiesti}, Amazon ne offre {pezzi} per volta. Prendo {'quello' if pezzi == 1 else 'quelli'}.")
    pag = leggi_pagina(page, p["asin"])
    ok, motivo = valuta(p, pag)
    if not ok:
        registra(f"{p['nome']}: {motivo}")
        return "riprova"

    if not comincia():
        return "annullato"
    if pag["subito"]:
        page.locator("#buy-now-button").locator("visible=true").first.click(no_wait_after=True)
    else:
        fermo = passa_dal_carrello(page, pezzi, base(p["asin"]))
        if fermo == FINITO:
            return finito()
        if fermo:
            return chiudi("sospeso", "sospeso", fermo)

    fine = time.time() + ATTESA_CASSA
    fr, b, rifiuti, guarda = None, None, 0, time.time() + 4
    while time.time() < fine:
        page.wait_for_timeout(100)
        if confermato(page):
            return chiudi("acquistato", "acquistato", "Amazon ha confermato l'ordine subito (1-Click attivo?). Controlla «I miei ordini».")
        if doppione(page) and not ancora:
            return chiudi("sospeso", "doppione", DOPPIONE)
        fr, b = pulsante_ordine(page)
        if b:
            break
        if time.time() > guarda or PAGINA_FINITO.search(urllib.parse.urlsplit(page.url).path):
            guarda = time.time() + 1
            if sfumato(page):
                return finito()
        prima = page.url
        if rifiuti < 3 and rifiuta_prime(page):
            rifiuti += 1
            registra("Pubblicità di Prime: ho scelto «No grazie».")
            try:  # aspetta solo il tempo che la pagina cambi
                page.wait_for_url(lambda u: u != prima, wait_until="commit", timeout=5000)
            except PWError:
                pass
            fine = time.time() + ATTESA_CASSA
            continue
        serve_id = dogana(page)
        if serve_id and dogana_salvata(page):
            fine = time.time() + ATTESA_CASSA
            continue
        if serve_id or blocco(page):
            p["stato"], p["nota"] = "attivo", ""  # il pulsante dell'ordine non è stato premuto: si può riprovare
            salva(conf)
            if serve_id:
                attendi_dogana(page, visibile, reale and bool(conf.get("finestra")))
            else:
                attendi_utente(page, visibile)
            if not comincia():
                return "annullato"
            fine = time.time() + ATTESA_CASSA
    if not b and sfumato(page):
        return finito()
    if not b:
        return chiudi("sospeso", "sospeso", "Non riconosco la pagina della cassa: niente ordine. "
                                            "Ho salvato foto e struttura in dati/ultima_cassa.")

    tot = totale_stabile(fr, paese(p["asin"]) == "uk")
    if tot is None:
        return chiudi("sospeso", "sospeso", "Non riesco a leggere il totale alla cassa: niente ordine. Ho salvato foto e struttura in dati/ultima_cassa.")
    articoli, sped = prezzo(pag["prezzo"]) * pezzi, p.get("spedizione_max", 0)
    if tot > articoli + sped + (0.05 if paese(p["asin"]) == "uk" else 0.001):  # la conversione arrotonda
        return chiudi("sospeso", "sospeso", f"Totale alla cassa {euro(tot)}: sono {euro(tot - articoli)} in più del prezzo, "
                                            f"e hai accettato al massimo {euro(sped)} di spedizione. Niente ordine.")
    if speso(conf) + tot > conf["spesa_massima_totale"] + 0.001:
        return chiudi("sospeso", "sospeso", f"Con {euro(tot)} supererei la spesa massima totale di {euro(conf['spesa_massima_totale'])}: niente ordine.")
    if not reale:
        return chiudi("attivo", "prova_ok", f"Prova riuscita: sono arrivato alla cassa in {secondi()}, totale {euro(tot)}. Non ho ordinato niente.")

    with SERRATURA:
        p["totale"], p["quando"] = tot, time.strftime("%Y-%m-%d %H:%M")
        e = elenco_di(conf, p) if not p.get("presi") else None  # più ordini per i pezzi dello stesso articolo contano come un acquisto
        if e:
            e["ordini"] = e.get("ordini", 0) + 1
        salva(conf)
    registra(f"Premo il pulsante dell'ordine dopo {secondi()}, totale {euro(tot)}.")
    inizio, avvisato, chiesto, bloccata = time.time(), False, False, 0.0
    ripetuto = doppione(page)   # vero quando ho già confermato ad Amazon che voglio un altro ordine uguale: lo faccio una volta sola
    b.click(no_wait_after=True)
    ordine = storico.nuovo_ordine(DATI, asin=p["asin"], nome=p["nome"], foto=p.get("foto", ""), pezzi=pezzi, totale=tot, secondi=round(inizio - partenza, 1), esito="in_corso")
    while time.time() < inizio + ATTESA_CONFERMA:
        page.wait_for_timeout(300)
        if ancora and not ripetuto and doppione(page) and time.time() < inizio + 20:
            fr, b = pulsante_ordine(page)
            if not b:
                continue
            if totale_stabile(fr, paese(p["asin"]) == "uk") == tot:
                ripetuto = True
                registra("Amazon segnala un ordine uguale recente: confermo, ne vuoi più di uno.")
                b.click(no_wait_after=True)
                continue
        if doppione(page) and not ripetuto:
            p["totale"] = 0  # questo secondo ordine non è partito
            if e:
                e["ordini"] -= 1
            return chiudi("sospeso", "doppione", DOPPIONE)
        if rifiutato(page):
            resta = 1 if p.get("senza_fine") else mancanti(p) - pezzi
            if conf.get("oltre_rifiuto") and resta > 0:   # l'ordine esiste e lo paghi tu con calma: intanto cerco gli altri pezzi
                with SERRATURA:
                    TENTATI.pop(p["asin"], None)
                    p["presi"], p["gia_speso"], p["totale"] = p.get("presi", 0) + pezzi, round(p.get("gia_speso", 0) + tot, 2), 0
                return chiudi("attivo", "non_pagato", f"PAGAMENTO RIFIUTATO dalla banca ({euro(tot)}). Amazon ha creato l'ordine ma non lo spedisce "
                              "finché non lo paghi: completalo da «I miei ordini». Intanto continuo a cercare altri pezzi.")
            return chiudi("non_pagato", "non_pagato", f"PAGAMENTO RIFIUTATO dalla banca ({euro(tot)}). Amazon ha creato l'ordine ma non lo spedisce "
                          "finché non lo paghi: completalo da «I miei ordini». Non riprovo da solo.")
        if confermato(page):
            with SERRATURA:
                TENTATI.pop(p["asin"], None)
                sempre = bool(p.get("senza_fine"))
                p["presi"], resta = p.get("presi", 0) + pezzi, 1 if sempre else mancanti(p) - pezzi
                if resta > 0:  # il prossimo ordine parte da zero, ma questo resta nella spesa
                    p["gia_speso"], p["totale"] = round(p.get("gia_speso", 0) + tot, 2), 0
            quanti = f"ORDINATI {pezzi} pezzi, {p['presi']} in tutto," if sempre else "ORDINATO" if p.get("quantita", 1) == 1 else f"ORDINATI {p['presi']} pezzi su {p['quantita']}"
            return chiudi("attivo" if resta > 0 else "acquistato", "acquistato", f"{quanti} per {euro(tot)}. Controlla «I miei ordini»."
                          + (" Continuo finché ce n'è." if sempre else f" Continuo a cercare {'l’ultimo' if resta == 1 else f'gli altri {resta}'}." if resta > 0 else ""))
        dalla_banca = banca(page)
        STATO["fase"] = "banca" if dalla_banca else "acquisto"
        if dalla_banca == "bloccata":
            bloccata = bloccata or time.time()
            if time.time() > bloccata + ATTESA_BLOCCATA:
                msg = (f"Ho inviato l'ordine da {euro(tot)}, ma la pagina di verifica della banca è bloccata e non vedo la conferma. "
                       "L'ordine può essere passato lo stesso: controlla «I miei ordini». Non riprovo da solo."
                       + ("" if visibile else " Per le prossime volte prova «Mostra la finestra durante gli acquisti», in Impostazioni."))
                notifica(f"⚠️ PELLAZBOT\n{p['nome']}\n{msg}\n{indirizzo(p['asin'])}")
                return chiudi("da_verificare", "da_verificare", msg)
        else:
            bloccata = 0.0
        if dalla_banca == "verifica" and not chiesto and time.time() > inizio + 3:  # un controllo automatico passa da solo in un attimo
            chiesto = avvisato = True
            registra("La banca chiede una verifica.")
            notifica(f"🏦 PELLAZBOT\n{p['nome']}\nLa banca chiede di approvare il pagamento di {euro(tot)}. "
                     + (f"Completa nella finestra aperta sul PC, entro {ATTESA_CONFERMA // 60} minuti." if visibile else
                        f"Se ti arriva la richiesta nell'app della banca, approvala entro {ATTESA_CONFERMA // 60} minuti. Se invece vuole un codice, "
                        "attiva «Mostra la finestra durante gli acquisti», in Impostazioni."))
        if not avvisato and not dalla_banca and time.time() > inizio + AVVISO_DOPO:
            avvisato = True
            registra("Ordine inviato, conferma non ancora vista.")
            notifica(f"⚠️ PELLAZBOT\n{p['nome']}\nOrdine inviato per {euro(tot)}, ma non vedo ancora la conferma. Controlla «I miei ordini» "
                     f"e l'app della banca. Non riprovo da solo.\n{indirizzo(p['asin'])}")
            diagnosi(page)
    return chiudi("da_verificare", "da_verificare", "Ho premuto il pulsante dell'ordine ma non vedo la conferma. "
                  "Controlla «I miei ordini» e l'app della banca. Non riprovo da solo.")


# --------------------------------------------------------------------------- monitoraggio

def apri_browser(pw, headless: bool = True):
    """Invisibile, tranne quando devi scrivere tu accesso, password o codici."""
    DATI.mkdir(exist_ok=True)
    return pw.chromium.launch_persistent_context(str(DATI / "browser"), channel="msedge", headless=headless, locale="it-IT",
                                                 **({"viewport": {"width": 1366, "height": 900}} if headless else {"no_viewport": True}))


def controlla(ctx, page, conf: dict, p: dict, modo: str, visibile: bool = False):
    """Un controllo di un prodotto. modo: prova | cassa | reale. Restituisce (pagina, esito)."""
    STATO.update(fase="controllo", asin=p["asin"], prossimo=0.0)
    pag = apri_prodotto(page, p["asin"], visibile)
    foto = pag["foto"] if pag["foto"].startswith("https://m.media-amazon.com/") else ""
    if (pag["titolo"], foto) != (p["nome"], p.get("foto", "")):
        with SERRATURA:
            p["nome"], p["foto"] = pag["titolo"] or p["nome"], foto
            salva(conf)
    if modo != "prova" and pag["ospite"]:
        motivo = f"non sei collegato ad {sito(p['asin'])}"
        VISTO[p["asin"]] = {"ora": time.time(), "motivo": motivo, "prezzo": prezzo(pag["prezzo"]), "vendibile": pag["compra"], "ok": False, "scritto": time.time()}
        avvisa(f"Non risulti collegato ad {sito(p['asin'])}: accedi da «Impostazioni»." + (" Intanto continuo con gli altri paesi." if paese(p["asin"]) and modo == "reale" else ""))
        return page, "ospite"
    with SERRATURA:
        if fissa_massimo(p, pag):
            salva(conf)
            registra(f"{p['nome'][:60]}: ora costa {euro(p['base'])}, lo compro da {euro(p['prezzo_max'])} in giù.")
    ok, motivo = valuta(p, pag)
    fermo = ""
    if p.get("di_passaggio") and modo == "reale":
        fermo = solo_avviso(conf, p)
        modo = "prova" if fermo else modo
    vecchio, ora = VISTO.get(p["asin"], {}), time.time()
    scrivi = modo == "cassa" or ok or vecchio.get("motivo") != motivo or ora - vecchio.get("scritto", 0) > 600
    VISTO[p["asin"]] = {"ora": ora, "motivo": motivo, "prezzo": prezzo(pag["prezzo"]), "vendibile": pag["compra"], "ok": ok,
                        "scritto": ora if scrivi else vecchio["scritto"]}
    if not p.get("di_passaggio") and (VISTO[p["asin"]]["prezzo"] or not pag["compra"]):
        storico.segna(DATI, p["asin"], VISTO[p["asin"]]["prezzo"] if pag["compra"] else None)
    if scrivi:  # nel registro solo i cambiamenti, più una riga ogni dieci minuti
        registra(f"{p['nome'][:60]}: {motivo}")
    if not ok:
        TENTATI.pop(p["asin"], None)   # se torna ancora, è un ritorno nuovo
        return page, "no"
    if modo == "prova":
        if p.get("nota") != motivo:  # un avviso solo finché la situazione non cambia
            p["nota"] = motivo
            salva(conf)
            if p.get("di_passaggio"):
                testo = (f"{p['nome']}\nOra {pag['prezzo']}, "
                         + (f"mentre {p['keepa']['simili']} articoli simili costano circa " if p["keepa"].get("simili") else "di solito circa ") + f"{euro(p['keepa']['media'])}.\n"
                         + (fermo or "In modalità reale lo comprerei adesso."))
                notifica(f"💡 PELLAZBOT: calo di prezzo\n{testo}\n{indirizzo(p['asin'])}")
                avvisa("Calo di prezzo\n\n" + testo)
            else:
                avvisa(f"{p['nome']}\n\n{motivo}. In modalità reale lo comprerei adesso.")
        return page, "comprerei"
    if conf.get("finestra") and not visibile:
        raise ServeFinestra
    esito = compra(page, conf, p, modo == "reale", visibile)
    if modo == "reale" and p["stato"] == "attivo" and esito != "annullato":  # c'era e non l'ho preso, o mancano dei pezzi
        if not insiste(conf, p):
            scalda(conf, p)
    if esito == "da_verificare":  # non chiude quella pagina: il pagamento potrebbe essere ancora in corso
        page = ctx.new_page()
    return page, esito


def interrotto(p: dict, modo: str) -> None:
    if modo == "cassa":  # nella prova il pulsante dell'ordine non si preme mai
        with SERRATURA:
            p["stato"], p["nota"] = "attivo", ""
            salva(leggi())
        return avvisa(f"{p['nome']}\n\nProva interrotta prima della fine. Non ho ordinato niente.")
    msg = f"{p['nome']}\n\nInterrotto durante l'acquisto. Controlla «I miei ordini»: non riprovo da solo."
    if modo == "reale":
        notifica(f"⚠️ PELLAZBOT\n{msg}\n{indirizzo(p['asin'])}")
    avvisa(msg)


def con_finestra(pw, conf: dict, p: dict, modo: str, motivo: ServeUtente) -> bool:
    """Amazon chiede password o verifica, o vuoi vedere gli acquisti: riapre il prodotto in una finestra visibile. Vero se si può continuare."""
    scelta = isinstance(motivo, ServeFinestra)
    msg = f"{motivo} per «{p['nome'][:60]}». Apro una finestra sul PC: completa lì entro {ATTESA_UTENTE // 60} minuti e continuo da solo."
    if scelta:
        registra(f"{p['nome'][:60]}: apro la finestra per l'acquisto.")
    else:
        if modo == "reale":
            notifica("🔑 PELLAZBOT\n" + msg)
        avvisa(msg + ("\n\nScegli «Codice Fiscale» dal menu, scrivilo e premi Continue: Amazon lo ricorda per i prossimi ordini." if isinstance(motivo, ServeDogana)
                      else "\n\nSe c'è, spunta «Resta connesso»."))
    ctx = apri_browser(pw, headless=False)
    try:
        controlla(ctx, ctx.pages[0] if ctx.pages else ctx.new_page(), conf, p, modo, visibile=True)
        return True
    except (ServeUtente, LookupError, RuntimeError, PWError) as e:
        if p["stato"] == "in_corso":
            interrotto(p, modo)
            return scelta
        if scelta and not isinstance(e, ServeUtente):  # pagina non caricata o finestra chiusa prima dell'ordine: riprova al prossimo giro
            registra(f"{p['nome'][:60]}: acquisto non partito ({str(e).splitlines()[0][:100]}).")
            return True
        avvisa(f"Richiesta di Amazon non completata ({str(e).splitlines()[0]}). Mi fermo: riavvia quando sei al PC.")
        return False
    finally:
        try:
            ctx.close()
        except PWError:
            pass


def dormi(page, secondi: float) -> bool:
    """Aspetta. Falso se nel frattempo hai chiesto di fermarti."""
    fine = time.time() + secondi
    while time.time() < fine and not FERMA.is_set():
        page.wait_for_timeout(min(500, max(1, (fine - time.time()) * 1000)))
    return not FERMA.is_set()


def prioritari(conf: dict) -> list[str]:
    """I prodotti attivi da controllare più spesso: al massimo MAX_PRIORITARI."""
    return [p["asin"] for p in conf["prodotti"] if p.get("priorita") and p["stato"] == "attivo"][:MAX_PRIORITARI]


def scalda(conf: dict, p: dict) -> None:
    """Corsia veloce: un prodotto appena tornato spesso ricompare. Per qualche minuto lo controllo più spesso."""
    if conf.get("corsia") and not p.get("di_passaggio"):
        if CALDI.get(p["asin"], 0) < time.time():
            registra(f"{p['nome'][:60]}: corsia veloce per {conf['corsia']} minuti.")
        CALDI[p["asin"]] = time.time() + conf["corsia"] * 60


def insiste(conf: dict, p: dict) -> bool:
    """Vero se risulta disponibile ma sfuma da più di una corsia veloce intera: ci riprovo ancora, ma con più calma."""
    primo, ultimo = TENTATI.get(p["asin"], (0, 0))
    if ultimo and time.time() - ultimo > 5 * RIPROVA_LENTA:
        TENTATI.pop(p["asin"], None)   # è un ritorno nuovo
        return False
    return bool(ultimo) and time.time() - primo > conf.get("corsia", 0) * 60


def caldi(conf: dict) -> dict[str, float]:
    """I prodotti nella corsia veloce e fino a quando: i più recenti, al massimo MAX_CALDI."""
    ora = time.time()
    for x in [x for x, fine in list(CALDI.items()) if fine <= ora]:
        CALDI.pop(x, None)
    if not CALDI or not conf.get("corsia"):
        return {}
    vivi = {p["asin"] for p in conf["prodotti"] if p["stato"] in ("attivo", "in_corso")}
    return dict(sorted(((x, f) for x, f in list(CALDI.items()) if x in vivi), key=lambda c: -c[1])[:MAX_CALDI])


def seguito(conf: dict, p: dict) -> bool:
    """Vero se una lista letta da poco tiene già d'occhio il prezzo di questo prodotto."""
    if p.get("presi"):
        return False  # mancano dei pezzi: guardo la pagina al ritmo normale
    l = LISTE.get(p.get("elenco", ""), {})
    return p["asin"] in l.get("prezzi", {}) and time.time() - l["ora"] < max(300, 3 * conf["intervallo"])


def pausa(conf: dict, p: dict, errori: int) -> int:
    """Secondi tra due controlli dello stesso prodotto. Se Amazon è in difficoltà o limita, rallenta fino a 30 minuti."""
    base = INTERVALLO_PRIORITARIO if p["asin"] in prioritari(conf) or p["asin"] in caldi(conf) else RIPASSO if seguito(conf, p) else max(INTERVALLO_MIN, conf["intervallo"])
    if insiste(conf, p):
        base = max(base, RIPROVA_LENTA)
    return max(base, min(1800, base * 2 ** min(errori, 7))) if errori else base


def conf_keepa() -> dict:
    """Impostazioni di Keepa. Senza chiave salvata la ricerca è spenta."""
    k = {**json.loads(json.dumps(keepa.BASE)), **leggi().get("keepa", {})}
    k["acceso"] = k["acceso"] and segreto_salvato("keepa.bin")
    return k


def salva_keepa(**cambi) -> None:
    with SERRATURA:
        conf = leggi()
        conf["keepa"] = {**json.loads(json.dumps(keepa.BASE)), **conf.get("keepa", {}), **cambi}
        salva(conf)


def spegni_keepa(motivo: str) -> None:
    salva_keepa(acceso=False)  # le ricerche su Amazon continuano
    avvisa(f"Ricerca con Keepa spenta. {motivo}")


def presi_oggi(conf: dict) -> int:
    """Ordini di oggi nati da una segnalazione di Keepa, anche se poi tolti dalla lista."""
    oggi = time.strftime("%Y-%m-%d")
    return len({x for x, g in conf_keepa()["ordini"].items() if g == oggi}
               | {p["asin"] for p in conf["prodotti"] if p.get("keepa") and p["stato"] in ORDINATI and p.get("quando", "").startswith(oggi)})


def solo_avviso(conf: dict, p: dict) -> str:
    """Perché un calo di prezzo in modalità reale va solo notificato. Vuoto = si può comprare."""
    k = conf_keepa()
    if p["keepa"].get("da_poco"):
        return "Non lo compro: lo osservo da meno di un giorno, non so ancora se quello è il suo prezzo abituale."
    if p["keepa"].get("simili") and k["simili"] != "compra":
        return "Non lo compro: per il confronto con gli articoli simili hai scelto «Avvisa soltanto». Guarda che sia davvero lo stesso tipo di articolo."
    if presi_oggi(conf) >= k["al_giorno"]:
        return f"Non lo compro: oggi ho già raggiunto il limite di {k['al_giorno']}."
    if speso(conf) + p["keepa"]["prezzo"] > conf["spesa_massima_totale"] + 0.001:
        return "Non lo compro: supererei la spesa massima totale."
    return ""


class Cacce:
    """Keepa e le ricerche su Amazon, viste dal motore come una sola fonte di articoli da verificare."""

    def __init__(self):
        esclusi = lambda: {p["asin"] for p in leggi()["prodotti"]}
        self.keepa = keepa.Caccia(conf_keepa, lambda: leggi_segreto("keepa.bin"), esclusi, registra, spegni_keepa)
        self.ricerche = ricerche.Ricerche(conf_keepa, esclusi, registra, base=lambda: BASE, file=DATI / "prezzi.json", prezzo=prezzo, blocco=blocco,
                                          ogni=lambda: max(RITMO_RICERCHE, leggi()["intervallo"]))

    def accesa(self) -> bool:
        return self.keepa.accesa() or self.ricerche.accesa()

    def prossimo(self) -> dict | None:
        return self.ricerche.prossimo() or self.keepa.prossimo()

    def metti(self, p: dict) -> None:
        (self.ricerche if p["keepa"].get("fonte") else self.keepa).metti(p)

    def chiudi(self) -> None:
        self.keepa.chiudi()
        self.ricerche.chiudi()


def archivia(conf: dict, p: dict, esito: str, caccia) -> None:
    """Dopo la verifica una segnalazione resta in lista solo se è diventata un ordine."""
    with SERRATURA:
        k = conf_keepa()
        ordinato = p["stato"] in ORDINATI
        if ordinato:
            p.pop("di_passaggio", None)
            k["ordini"][p["asin"]] = time.strftime("%Y-%m-%d")
        elif p in conf["prodotti"]:
            conf["prodotti"].remove(p)
            VISTO.pop(p["asin"], None)
        p["keepa"]["tentativi"] = p["keepa"].get("tentativi", 0) + 1
        if esito == "errore" and not ordinato and p["stato"] == "attivo" and p["keepa"]["tentativi"] < 3:
            caccia.metti(p)  # pagina non caricata: riprovo
        else:
            k["visti"][p["asin"]] = {"prezzo": p["keepa"]["prezzo"], "ora": time.time()}
        k["visti"] = {x: v for x, v in k["visti"].items() if time.time() - v["ora"] < 86400}
        salva_keepa(visti=k["visti"], ordini=k["ordini"])


def scegli(conf: dict, attivi: list[dict], ultimi: dict[str, float], errori: int, ora: float) -> tuple[dict | None, float]:
    """Prima gli affari appena visti in una lista, dal più scontato; poi il prodotto più in ritardo rispetto al proprio ritmo.
    Se non tocca a nessuno: (None, quando tocca al prossimo)."""
    affari = [(LISTE[p["elenco"]]["affari"][p["asin"]], p) for p in attivi
              if p["asin"] not in ultimi and p["asin"] in LISTE.get(p.get("elenco", ""), {}).get("affari", {})]
    if affari:
        return min(affari, key=lambda x: x[0])[1], ora
    scadenze = [(ultimi.get(p["asin"], 0) + pausa(conf, p, errori), p) for p in attivi]
    pronti = [((ora - ultimi.get(p["asin"], 0)) / pausa(conf, p, errori), p) for quando, p in scadenze if quando <= ora]
    if pronti:
        return max(pronti, key=lambda x: x[0])[1], ora
    return None, min(quando for quando, _ in scadenze)


def regole_articolo(limiti_lista: dict) -> dict:
    """Copia delle regole della lista per un suo articolo."""
    return json.loads(json.dumps({x: v for x, v in limiti_lista.items() if x != "singoli"}))


def applica_elenco(conf: dict, e: dict, letta: dict, ultimi: dict[str, float]) -> bool:
    """Allinea i prodotti alla lista e segna quali pagine aprire subito, togliendoli da `ultimi`. Vero se c'è un affare."""
    ora, articoli = time.time(), letta["articoli"]
    with SERRATURA:
        if e not in conf.get("elenchi", []):
            return False  # scollegata mentre la leggevo
        l = LISTE.setdefault(e["id"], {"prezzi": {}, "assenti": {}})
        prima, nuovi, tolti, cambiato = l["prezzi"], 0, 0, e["nome"] != letta["nome"]
        e["nome"] = letta["nome"]
        presenti = {p["asin"] for p in conf["prodotti"]}
        for x, d in articoli.items():
            if x not in presenti and x not in e["esclusi"]:
                conf["prodotti"].append({"asin": x, "nome": d["nome"][:120] or x, "foto": d["foto"] if d["foto"].startswith("https://m.media-amazon.com/") else "",
                                         **regole_articolo(e["limiti"]), "stato": "attivo", "nota": "", "elenco": e["id"]})
                nuovi += 1
        if letta["completa"]:
            for p in [p for p in conf["prodotti"] if p.get("elenco") == e["id"] and p["stato"] in ("attivo", "sospeso")]:
                n = l["assenti"][p["asin"]] = 0 if p["asin"] in articoli else l["assenti"].get(p["asin"], 0) + 1
                if n >= 3:  # non basta una lettura: Amazon a volte ne mostra una parte
                    conf["prodotti"].remove(p)
                    VISTO.pop(p["asin"], None)
                    tolti += 1
            resta = [x for x in e["esclusi"] if x in articoli]
            cambiato, e["esclusi"] = cambiato or resta != e["esclusi"], resta
        l.update(ora=ora, errore="", quanti=len(articoli), completa=letta["completa"], prezzi={x: d["prezzo"] for x, d in articoli.items()}, affari={})
        miei = [p for p in conf["prodotti"] if p.get("elenco") == e["id"] and p["stato"] == "attivo" and p["asin"] in articoli]
        for i, p in enumerate(miei):
            x, v, m = p["asin"], articoli[p["asin"]]["prezzo"], p["prezzo_max"]
            storico.segna(DATI, x, v)
            if m and v is not None and v <= m and x in prima and (prima[x] is None or prima[x] > m):
                scalda(conf, p)  # appena rientrato nei limiti
            diverso, motivo = x not in prima or prima[x] != v, ""
            if v is None:
                if diverso or x not in VISTO:
                    motivo = "non disponibile"
            elif senza_prezzo(p):
                motivo = f"disponibile a {euro(v)}: scrivi il prezzo massimo"
            elif m and v > m:
                motivo = f"disponibile a {euro(v)}, sopra il massimo di {euro(m)}"
            elif diverso or x not in ultimi or m and ora - ultimi[x] > RIPROVA_LISTA:  # nei limiti, o senza riferimento: decide la pagina
                ultimi.pop(x, None)
                if m:
                    l["affari"][x] = v / (p.get("base") or m)
                continue
            if motivo:
                vecchio = VISTO.get(x, {})
                VISTO[x] = {"ora": ora, "motivo": motivo, "prezzo": v, "vendibile": v is not None, "ok": False, "scritto": vecchio.get("scritto", 0)}
                if vecchio and vecchio["motivo"] != motivo:
                    registra(f"{p['nome'][:60]}: {motivo}")
            ultimi.setdefault(x, ora - RIPASSO * i / len(miei))  # i ripassi non cadono tutti insieme
        if nuovi or tolti or cambiato:
            salva(conf)
            registra(f"Lista «{e['nome']}»: {len(articoli)} articoli" + (f", {nuovi} nuovi" if nuovi else "") + (f", {tolti} tolti" if tolti else "")
                     + ("." if letta["completa"] else ". Amazon non l'ha mostrata tutta."))
        return bool(l["affari"])


class LettoreListe:
    """Legge le liste condivise in un browser a parte, senza il tuo accesso."""

    def __init__(self, pw):
        self.pw, self.browser, self.prossime, self.falliti = pw, None, {}, {}
        LISTE.clear()

    def tocca(self, conf: dict) -> float:
        """Quando va letta la prossima lista."""
        return min((self.prossime.get(e["id"], 0) for e in conf.get("elenchi", []) if not completata(e)), default=float("inf"))

    def leggi(self, conf: dict, ultimi: dict[str, float]) -> bool:
        """Legge la lista più in ritardo. Vero se dentro c'è un affare da verificare subito."""
        e = min((e for e in conf.get("elenchi", []) if not completata(e)), key=lambda e: self.prossime.get(e["id"], 0), default=None)
        if not e:
            return False  # scollegata in questo istante
        affare = False
        x, ogni = e["id"], max(INTERVALLO_MIN, conf["intervallo"])
        STATO.update(fase="lista", asin="", prossimo=0.0)
        try:
            if not self.browser:
                self.browser = self.pw.chromium.launch(channel="msedge", headless=True)
                self.page = self.browser.new_page(locale="it-IT", viewport={"width": 1366, "height": 900})
            affare = applica_elenco(conf, e, leggi_elenco(self.page, x), ultimi)
            self.falliti[x] = 0
        except (LookupError, RuntimeError, PWError) as err:
            msg, n = str(err).splitlines()[0][:150], self.falliti.get(x, 0) + 1
            self.falliti[x] = n
            l = LISTE.setdefault(x, {"ora": 0.0, "prezzi": {}, "assenti": {}, "quanti": 0, "completa": False})
            if l.get("errore") != msg:
                (avvisa if isinstance(err, LookupError) else registra)(f"Lista «{e['nome'] or x}»: {msg}. Intanto controllo i suoi articoli uno per uno.")
            l["errore"] = msg
            ogni = max(ogni, min(1800, ogni * 2 ** min(n, 7)))
            if isinstance(err, PWError):
                self.chiudi()
        self.prossime[x] = time.time() + ogni
        return affare

    def chiudi(self) -> None:
        try:
            if self.browser:
                self.browser.close()
        except PWError:
            pass
        self.browser = None


def monitora(modo: str, solo: tuple = ()) -> None:
    """Controlla e compra finché non lo fermi. Se si ferma da solo te lo scrive. `solo`: segue questi prodotti e basta."""
    perche = "errore imprevisto"
    try:
        perche = _monitora(modo, solo)
    except Exception as e:
        perche = f"errore imprevisto ({type(e).__name__})"
        raise
    finally:
        if perche and not FERMA.is_set():
            notifica(f"⏹️ PELLAZBOT si è fermato da solo: {perche}.\nPer farlo ripartire apri l'HUD e premi Avvia.")


def _monitora(modo: str, solo: tuple = ()) -> str:
    """Restituisce perché si è fermato da solo; vuoto se l'hai fermato tu o se ha finito."""
    conf = leggi()
    registra(f"Avvio in modalità {modo}, {'solo un prodotto, ' if len(solo) == 1 else f'solo {len(solo)} prodotti, ' if solo else ''}browser invisibile.")
    SCOLLEGATI.clear(), CALDI.clear(), TENTATI.clear()
    with sync_playwright() as pw:
        ctx = apri_browser(pw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        errori, ultimi, calma, liste = 0, {}, 0.0, LettoreListe(pw)
        with SERRATURA:  # segnalazioni di Keepa rimaste a metà per una chiusura improvvisa
            conf["prodotti"][:] = [p for p in conf["prodotti"] if not (p.get("di_passaggio") and p["stato"] == "attivo")]
        if modo == "reale" and "keepa" in conf:
            salva_keepa(visti={})  # ciò che in Prova era solo segnalato ora si può comprare
        caccia = Cacce()
        for v in VISTO.values():
            v["scritto"] = 0  # nuova sessione: riscrive l'esito di tutti
        try:
            while True:
                attivi = [p for p in conf["prodotti"] if p["stato"] == "attivo" and not senza_prezzo(p) and not lista_chiusa(conf, p)
                          and paese(p["asin"]) not in SCOLLEGATI and (not solo or p["asin"] in solo)]
                if solo and not attivi:
                    registra("Ho finito con i prodotti scelti: mi fermo.")
                    return ""
                if not attivi and not caccia.accesa() and all(completata(e) for e in conf.get("elenchi", [])):
                    registra("Acquisti delle liste completati: mi fermo." if conf.get("elenchi") else "Nessun prodotto attivo: mi fermo.")
                    return ""
                if not solo and liste.tocca(conf) <= time.time() >= calma:
                    affare = liste.leggi(conf, ultimi)
                    STATO["fase"] = "attesa"
                    if FERMA.is_set() or not affare and not dormi(page, PAUSA_TRA_PRODOTTI):  # un affare non aspetta
                        registra("Fermato.")
                        return ""
                    continue
                preda = None
                if not solo and time.time() >= calma:  # dopo un errore di Amazon non aggiungo altre visite
                    preda = caccia.prossimo()
                if preda and any(q["asin"] == preda["asin"] for q in conf["prodotti"]):
                    preda = None  # nel frattempo l'hai aggiunto tu
                if preda:
                    p = preda
                    with SERRATURA:
                        conf["prodotti"].append(p)
                elif attivi:
                    p, prossimo = scegli(conf, attivi, ultimi, errori, time.time())
                else:
                    p, prossimo = None, max(time.time() + 1, keepa.STATO["prossimo"]) if caccia.accesa() else float("inf")
                if not p:
                    prossimo = prossimo if solo else min(prossimo, max(calma, liste.tocca(conf)))
                    if STATO["asin"] or prossimo > STATO["prossimo"] + 1:
                        STATO["durata"] = max(1.0, prossimo - time.time())
                    STATO.update(fase="attesa", asin="", prossimo=prossimo)
                    if not dormi(page, min(1, prossimo - time.time())):
                        registra("Fermato.")
                        return ""
                    continue
                ultimi[p["asin"]], esito, presi = time.time(), "errore", p.get("presi", 0)
                try:
                    try:
                        page, esito = controlla(ctx, page, conf, p, modo)
                        while (modo == "reale" and esito in ("acquistato", "non_pagato") and p["stato"] == "attivo" and not FERMA.is_set()
                               and any(q is p for q in conf["prodotti"])):  # preso, e ne vuoi ancora: riprovo subito
                            ultimi[p["asin"]], esito = time.time(), "errore"
                            page, esito = controlla(ctx, page, conf, p, modo)
                        errori = 0
                        if esito == "ospite" and not paese(p["asin"]):
                            return "non risulti più collegato ad Amazon"
                        if esito == "ospite":  # gli altri paesi vanno avanti: questo lo riprovo al prossimo Avvia
                            SCOLLEGATI.add(paese(p["asin"]))
                            notifica(f"⚠️ PELLAZBOT\nNon risulti collegato ad {sito(p['asin'])}: i suoi prodotti restano fermi finché non accedi e premi di nuovo Avvia.")
                    except ServeUtente as e:
                        ctx.close()
                        if not con_finestra(pw, conf, p, modo, e):
                            return "Amazon chiedeva la password o una verifica e non è stata completata"
                        esito = "finestra"
                        if p["stato"] == "attivo" and p.get("presi", 0) > presi:
                            ultimi.pop(p["asin"], None)  # preso nella finestra, e ne vuoi ancora
                        ctx = apri_browser(pw)
                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    except LookupError as e:
                        p["stato"], p["nota"] = "sospeso", str(e)
                        salva(conf)
                        avvisa(f"{p['nome']}: {e}")
                    except (RuntimeError, PWError) as e:
                        if p["stato"] == "in_corso":
                            interrotto(p, modo)
                        if page.is_closed() or not ctx.pages:
                            registra("Browser chiuso: mi fermo.")
                            return "il browser si è chiuso"
                        errori += 1
                        calma = time.time() + min(1800, 30 * 2 ** min(errori, 6))
                        registra(f"{p['nome'][:60]}: {str(e).splitlines()[0]}. Rallento: lo riprovo tra {pausa(conf, p, errori)} secondi.")
                finally:
                    if p is preda:
                        archivia(conf, p, esito, caccia)
                STATO["fase"] = "attesa"
                if not dormi(page, PAUSA_TRA_PRODOTTI):
                    registra("Fermato.")
                    return ""
        except KeyboardInterrupt:
            registra("Fermato.")
            return ""
        except PWError:
            registra("Browser chiuso: mi fermo.")
            return "il browser si è chiuso"
        finally:
            caccia.chiudi()
            liste.chiudi()
            CALDI.clear()
            storico.scrivi(DATI)
            STATO.update(fase="fermo", asin="", prossimo=0.0)
            try:
                ctx.close()
            except PWError:
                pass


# --------------------------------------------------------------------------- menu

def importo(testo: str) -> float:
    t = str(testo).replace("€", "").strip()
    if not re.fullmatch(r"\d{1,6}([.,]\d{1,2})?", t):
        raise ValueError("Scrivi un importo, per esempio 499,90")
    return float(t.replace(",", "."))


def limiti(pmax: float, quantita: int, sped: float, venditori: str, calo: int = 0, singoli: bool = False) -> dict:
    """Le regole d'acquisto di un prodotto o di una lista. ValueError se non vanno bene.
    singoli: solo per le liste, il massimo si scrive articolo per articolo."""
    if calo and not 5 <= calo <= 95:
        raise ValueError("Il calo va da 5 a 95%.")
    if pmax <= 0 and not calo and not singoli:
        raise ValueError("Il prezzo massimo deve essere maggiore di zero.")
    if not 1 <= quantita <= 5:
        raise ValueError("Quantità da 1 a 5.")
    # con il calo il massimo resta 0, cioè non compra, finché non conosco il prezzo di riferimento
    return {"prezzo_max": 0.0 if calo or singoli else pmax, "quantita": quantita, "spedizione_max": sped, "venditori": regola_venditori(venditori),
            **({"singoli": True} if singoli else {"calo": calo} if calo else {})}


def collega_elenco(codice_lista: str, regole: dict, acquisti_max: int = 0) -> None:
    """Collega una Lista dei desideri o, se c'è già, ne cambia i limiti anche ai suoi prodotti non ancora ordinati.
    Un massimo scritto a mano per un singolo articolo resta."""
    with SERRATURA:
        conf = leggi()
        elenchi = conf.setdefault("elenchi", [])
        e = next((e for e in elenchi if e["id"] == codice_lista), None)
        if not e:
            if len(elenchi) >= MAX_ELENCHI:
                raise ValueError(f"Puoi collegare al massimo {MAX_ELENCHI} liste.")
            e = {"id": codice_lista, "nome": "", "esclusi": []}
            elenchi.append(e)
        e["limiti"], e["acquisti_max"] = regole, acquisti_max  # il conto degli ordini già fatti resta
        for p in conf["prodotti"]:
            if p.get("elenco") == codice_lista and p["stato"] in ("attivo", "sospeso"):
                p.pop("calo", None)
                base, mio = p.pop("base", None), p["prezzo_max"] if p.get("proprio") else 0
                p.update(regole_articolo(regole))
                if mio:
                    p.pop("calo", None)
                    p["prezzo_max"] = mio
                if p.get("presi") and not mancanti(p):
                    p["stato"], p["nota"] = "acquistato", "Pezzi richiesti già ordinati."
                if base and p.get("calo"):
                    p.update(base=base, prezzo_max=round(base * (1 - p["calo"] / 100), 2))
        salva(conf)


def scollega_elenco(codice_lista: str) -> None:
    """Toglie la lista e i suoi prodotti; quelli già ordinati restano."""
    with SERRATURA:
        conf = leggi()
        conf["elenchi"] = [e for e in conf.get("elenchi", []) if e["id"] != codice_lista]
        for p in [p for p in conf["prodotti"] if p.get("elenco") == codice_lista]:
            if p["stato"] in ORDINATI:
                p.pop("elenco")
            else:
                conf["prodotti"].remove(p)
                VISTO.pop(p["asin"], None)
        LISTE.pop(codice_lista, None)
        salva(conf)


def prezzi_elenco(codice_lista: str, prezzi: dict[str, float]) -> None:
    """Il massimo di singoli articoli di una lista. Zero = torna alla regola della lista."""
    with SERRATURA:
        conf = leggi()
        e = next((e for e in conf.get("elenchi", []) if e["id"] == codice_lista), None)
        if not e:
            raise ValueError("Lista non trovata.")
        for p in conf["prodotti"]:
            if p.get("elenco") != codice_lista or p["asin"] not in prezzi or p["stato"] not in ("attivo", "sospeso"):
                continue
            v = prezzi[p["asin"]]
            if v:
                p.pop("calo", None)
                p.pop("base", None)
                p.update(prezzo_max=v, proprio=True)
            elif p.pop("proprio", None):
                r = regole_articolo(e["limiti"])
                p.update({x: r[x] for x in ("prezzo_max", "calo") if x in r})
            LISTE.get(codice_lista, {}).get("prezzi", {}).pop(p["asin"], None)  # alla prossima lettura lo riguardo subito
        salva(conf)


def nuovo_prodotto(link: str, pmax: float, quantita: int, sped: float, venditori: str, calo: int = 0, senza_fine: bool = False) -> dict:
    """Aggiunge un prodotto alla lista. ValueError, con la spiegazione, se qualcosa non va."""
    asin = codice(link)
    if not asin:
        raise ValueError("Non riconosco il link. Deve contenere /dp/ seguito dal codice (non i link corti amzn.eu) ed essere di Amazon.it, .de, .fr, .es, .nl o .co.uk.")
    regole = limiti(pmax, quantita, sped, venditori, calo)
    m = re.search(r"amazon\.[a-z.]+/([^/?]+)/dp/", link, re.I)
    nome = urllib.parse.unquote(m.group(1)).replace("-", " ")[:120] if m else asin
    with SERRATURA:
        conf = leggi()
        if any(p["asin"] == asin for p in conf["prodotti"]):
            raise ValueError("È già nella lista.")
        p = {"asin": asin, "nome": nome, "foto": "", **regole, "stato": "attivo", "nota": "", **({"senza_fine": True} if senza_fine else {})}
        conf["prodotti"].append(p)
        salva(conf)
    return p


def regola_venditori(v: str) -> str | list[str]:
    """Vuoto = solo Amazon, * = chiunque, altrimenti nomi separati da virgola."""
    v = v.strip()
    return "amazon" if not v.strip(", ") else "qualsiasi" if v == "*" else [x.strip() for x in v.split(",") if x.strip()]


def chiedi_euro(domanda: str, vuoto: float | None = None) -> float:
    while True:
        t = input(domanda).strip()
        if not t and vuoto is not None:
            return vuoto
        try:
            return importo(t)
        except ValueError as e:
            print(f"  {e}")


def finestra_accesso(finito, x: str = "") -> bool:
    """Apre Amazon in una finestra visibile, sul sito del paese scelto, finché `finito()` è vero o la chiudi tu.

    Vero se hai fatto un nuovo accesso: l'account potrebbe essere un altro."""
    STATO["fase"], dentro, rifatto = "password", set(), False
    try:
        with sync_playwright() as pw:
            ctx = apri_browser(pw, headless=False)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                try:
                    page.goto(SITI.get(x, BASE))
                except PWError:
                    if not ctx.pages:
                        raise
                    registra(f"{sito('.' + x)} non si è aperto: ricarica la pagina.")
                visti: dict = {}
                while ctx.pages and not finito():
                    ctx.pages[0].wait_for_timeout(400)
                    for page in ctx.pages:
                        if urllib.parse.urlsplit(page.url).path.startswith(("/ap/", "/ax/claim")):
                            dentro.add(page)
                        elif page in dentro:  # uscito dalla pagina di accesso
                            rifatto = True
                        if page.url != visti.get(page):  # spunta «Resta connesso» una volta per pagina: puoi sempre toglierla
                            visti[page] = page.url
                            resta_connesso(page)
                ctx.close()
            except PWError:  # finestra chiusa a mano
                pass
    finally:
        STATO["fase"] = "fermo"
    return rifatto


def accedi() -> None:
    with sync_playwright() as pw:
        ctx = apri_browser(pw, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(BASE)
        print("\nAccedi ad Amazon nella finestra aperta (spunta «Resta connesso»).")
        print("Controlla anche: indirizzo e pagamento predefiniti giusti, 1-Click DISATTIVATO.")
        input("Quando hai finito premi Invio qui. ")
        try:
            ctx.close()
        except PWError:
            pass


def aggiungi() -> None:
    link = input("Link del prodotto su Amazon.it: ")
    pmax = chiedi_euro("Prezzo massimo per un pezzo: ")
    q = input("Quantità [1]: ").strip() or "1"
    sped = chiedi_euro("Spedizione massima accettata [0]: ", 0.0)
    v = input("Venditore: Invio = solo Amazon, * = chiunque, oppure nomi separati da virgola: ")
    try:
        nuovo_prodotto(link, pmax, int(q) if q.isdigit() else 0, sped, v)
        print("Aggiunto.")
    except ValueError as e:
        print(e)


def elenco() -> dict:
    conf = leggi()
    print(f"\nControllo ogni {max(INTERVALLO_MIN, conf['intervallo'])} s · spesa massima totale {euro(conf['spesa_massima_totale'])}"
          f" · già speso {euro(speso(conf))}")
    for i, p in enumerate(conf["prodotti"], 1):
        v = p["venditori"] if isinstance(p["venditori"], str) else ", ".join(p["venditori"])
        print(f" {i}. [{p['stato']}] {p['nome'][:70]}  max {euro(p['prezzo_max'])} x{p['quantita']}, spedizione max {euro(p['spedizione_max'])}, venditore: {v}")
        if p.get("nota"):
            print(f"      {p['nota']}")
    if not conf["prodotti"]:
        print(" (lista vuota)")
    return conf


def modifica() -> None:
    conf = elenco()
    n = input("\nNumero del prodotto (Invio = annulla): ").strip()
    if not n.isdigit() or not 1 <= int(n) <= len(conf["prodotti"]):
        return
    p = conf["prodotti"][int(n) - 1]
    s = input("r = rimuovi, a = riattiva, m = modifica i limiti: ").strip().lower()
    if s == "r":
        if p["stato"] in ("acquistato", "da_verificare", "non_pagato"):
            print("Nota: togliendolo, il suo importo non conta più nella spesa massima totale.")
        conf["prodotti"].remove(p)
    elif s == "a":
        riattiva(p)
    elif s == "m":
        p["prezzo_max"] = chiedi_euro(f"Prezzo massimo per un pezzo [{euro(p['prezzo_max'])}]: ", p["prezzo_max"])
        p["spedizione_max"] = chiedi_euro(f"Spedizione massima [{euro(p['spedizione_max'])}]: ", p["spedizione_max"])
    else:
        return
    salva(conf)
    print("Fatto.")


def avvia_reale() -> None:
    conf = elenco()
    attivi = [p for p in conf["prodotti"] if p["stato"] == "attivo" and not senza_prezzo(p)]
    if not attivi:
        return print("Nessun prodotto attivo.")
    print(f"\nMassimo possibile per i prodotti attivi: {euro(sum(limite_cassa(p) for p in attivi))}")
    conf["spesa_massima_totale"] = chiedi_euro(f"Spesa massima totale [{euro(conf['spesa_massima_totale'])}]: ", conf["spesa_massima_totale"])
    salva(conf)
    monitora("reale")


def prova_cassa() -> None:
    print("\nArrivo fino alla cassa con i prodotti attivi disponibili, leggo il totale e NON ordino.")
    print("Serve 1-Click disattivato sull'account: con 1-Click attivo, «Acquista ora» può ordinare subito.")
    if input("È disattivato? Scrivi SI: ").strip().upper() not in ("SI", "SÌ"):
        return
    conf = leggi()
    if not conf["spesa_massima_totale"]:
        conf["spesa_massima_totale"] = chiedi_euro("Spesa massima totale: ")
        salva(conf)
    monitora_cassa()


def monitora_cassa(solo: tuple = ()) -> None:
    """Un solo giro fino alla cassa, senza ordinare. `solo`: con questi prodotti e basta."""
    conf = leggi()
    registra("Prova fino alla cassa: leggo il totale e non ordino.")
    with sync_playwright() as pw:
        ctx = apri_browser(pw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            for p in [p for p in conf["prodotti"] if p["stato"] == "attivo" and not senza_prezzo(p) and (not solo or p["asin"] in solo)]:
                if FERMA.is_set():
                    break
                try:
                    page, esito = controlla(ctx, page, conf, p, "cassa")
                    if esito == "ospite" and not paese(p["asin"]):
                        break
                except ServeUtente as e:
                    ctx.close()
                    if not con_finestra(pw, conf, p, "cassa", e):
                        return
                    ctx = apri_browser(pw)
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                except (LookupError, RuntimeError, PWError) as e:
                    registra(f"{p['nome'][:60]}: {str(e).splitlines()[0]}")
            registra("Prova fino alla cassa finita.")
        finally:
            STATO.update(fase="fermo", asin="", prossimo=0.0)
            try:
                ctx.close()
            except PWError:
                pass


def prova_notifiche() -> None:
    arrivati = notifica("PELLAZBOT: notifica di prova.")
    print(f"Inviata su: {', '.join(arrivati)}." if arrivati else "Non inviata: collega Telegram o Discord dall'HUD.")


FINESTRE = {  # opzione → titolo, spiegazione, file cifrato
    "password": ("Password del tuo account Amazon", "Resta cifrata su questo PC e viene usata solo\nquando Amazon la richiede.", "accesso.bin"),
    "keepa": ("Chiave API di Keepa", "La trovi su keepa.com/api. Resta cifrata su questo PC.\nPuoi incollarla con Ctrl+V.", "keepa.bin"),
    "telegram": ("Token del tuo bot Telegram", "Te lo dà @BotFather. Resta cifrato su questo PC.\nPuoi incollarlo con Ctrl+V.", "telegram_nuovo.bin"),
    "discord": ("Webhook di Discord", "L'indirizzo copiato da Discord. Resta cifrato su questo PC.\nPuoi incollarlo con Ctrl+V.", "discord_nuovo.bin"),
}


def menu() -> None:
    serratura = socket.socket()
    try:
        serratura.bind(("127.0.0.1", PORTA_BLOCCO))
    except OSError:
        return print("Il programma è già aperto in un'altra finestra.")
    voci = {"1": accedi, "2": aggiungi, "3": elenco, "4": modifica, "5": lambda: monitora("prova"),
            "6": prova_cassa, "7": avvia_reale, "8": prova_notifiche}
    while True:
        print("\n=== PELLAZBOT ===\n 1. Accedi ad Amazon\n 2. Aggiungi un prodotto\n 3. Vedi la lista\n"
              " 4. Rimuovi, riattiva o modifica un prodotto\n 5. Avvia in PROVA (avvisa soltanto)\n"
              " 6. Prova fino alla cassa (non ordina)\n 7. Avvia in REALE (compra davvero)\n 8. Prova le notifiche\n 0. Esci")
        s = input("Scelta: ").strip()
        if s == "0":
            return
        if s in voci:
            try:
                voci[s]()
            except KeyboardInterrupt:
                print()
            except PWError as e:
                registra(f"Browser: {str(e).splitlines()[0]}")


if __name__ == "__main__":
    try:
        scelta = next((FINESTRE[x[2:]] for x in sys.argv[1:] if x[2:] in FINESTRE), None)
        if scelta:
            finestra_password(*scelta)
        else:
            menu()
    except (KeyboardInterrupt, EOFError):
        pass
