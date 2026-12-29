"""PELLAZBOT come un programma normale: avvia il motore (hud.py) senza finestra nera, apre l'HUD e resta vicino all'orologio.

Si apre con l'icona PELLAZBOT, creata da Avvia.cmd. Qui non ci sono regole di acquisto.
"""
import ctypes
import hashlib
import os
import subprocess
import sys
import threading
from collections import deque
from ctypes import wintypes as w
from pathlib import Path

NOME = "PELLAZBOT"
CARTELLA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CARTELLA))
import aggiorna  # noqa: E402  sta nella cartella sopra

FIRMA = NOME + "-" + hashlib.sha256(str(CARTELLA).lower().encode()).hexdigest()[:12]
CERCA_OGNI = 6 * 3600             # secondi tra una ricerca di aggiornamenti e l'altra, mentre è acceso
ATTESA_CHIUSURA = 8 * 60          # secondi: un ordine già iniziato può aspettare la banca fino a 5 minuti

u, k, sh = (ctypes.WinDLL(x, use_last_error=True) for x in ("user32", "kernel32", "shell32"))
LRESULT = ctypes.c_ssize_t
PROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
VISTA = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
WM_CLOSE, WM_TIMER, WM_LBUTTONUP, WM_RBUTTONUP, WM_CLIC_AVVISO = 0x10, 0x113, 0x202, 0x205, 0x405
ICONA, MOSTRA, SPEGNI, PRONTO, FINITO, NUOVO = (0x8000 + i for i in range(1, 7))   # messaggi interni


class Classe(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", PROC), ("a", ctypes.c_int), ("b", ctypes.c_int), ("istanza", w.HINSTANCE), ("icona", w.HICON),
                ("cursore", w.HANDLE), ("sfondo", w.HBRUSH), ("menu", w.LPCWSTR), ("nome", w.LPCWSTR)]


class Avviso(ctypes.Structure):   # NOTIFYICONDATAW
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT), ("uCallbackMessage", w.UINT), ("hIcon", w.HICON),
                ("szTip", w.WCHAR * 128), ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256), ("uVersion", w.UINT),
                ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD), ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON)]


for f, esito, *argomenti in (
        (u.DefWindowProcW, LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM), (u.RegisterClassW, w.ATOM, ctypes.POINTER(Classe)),
        (u.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID),
        (u.FindWindowW, w.HWND, w.LPCWSTR, w.LPCWSTR), (u.PostMessageW, w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM),
        (u.GetWindowThreadProcessId, w.DWORD, w.HWND, ctypes.POINTER(w.DWORD)), (u.AllowSetForegroundWindow, w.BOOL, w.DWORD),
        (u.LoadImageW, w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT), (u.EnumWindows, w.BOOL, VISTA, w.LPARAM),
        (u.GetWindowTextW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int), (u.GetClassNameW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int),
        (u.IsWindowVisible, w.BOOL, w.HWND), (u.IsIconic, w.BOOL, w.HWND), (u.ShowWindow, w.BOOL, w.HWND, ctypes.c_int), (u.SetForegroundWindow, w.BOOL, w.HWND),
        (u.CreatePopupMenu, w.HMENU), (u.AppendMenuW, w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR), (u.SetMenuDefaultItem, w.BOOL, w.HMENU, w.UINT, w.UINT),
        (u.TrackPopupMenu, ctypes.c_int, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID), (u.DestroyMenu, w.BOOL, w.HMENU),
        (u.SetTimer, ctypes.c_size_t, w.HWND, ctypes.c_size_t, w.UINT, w.LPVOID), (u.MessageBoxW, ctypes.c_int, w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT),
        (u.RegisterWindowMessageW, w.UINT, w.LPCWSTR), (u.GetMessageW, ctypes.c_int, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT),
        (k.CreateMutexW, w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR), (k.GetModuleHandleW, w.HMODULE, w.LPCWSTR),
        (sh.Shell_NotifyIconW, w.BOOL, w.DWORD, ctypes.POINTER(Avviso))):
    f.restype, f.argtypes = esito, argomenti


def errore(testo: str) -> int:
    u.MessageBoxW(None, testo, NOME, 0x30 | 0x10000)  # avviso, in primo piano
    return 1


def finestra_hud():
    """La finestra dell'HUD, non una scheda di Edge: quella ha nel titolo anche il nome del browser."""
    trovate = []

    @VISTA
    def guarda(h, _):
        t, c = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
        if u.IsWindowVisible(h) and u.GetWindowTextW(h, t, 64) and t.value == NOME and u.GetClassNameW(h, c, 64) and c.value.startswith("Chrome_WidgetWin"):
            trovate.append(h)
        return True
    u.EnumWindows(guarda, 0)
    return trovate[0] if trovate else None


class Programma:
    def __init__(self):
        self.indirizzo, self.chiudo, self.ultime = "", False, deque(maxlen=4)
        self.motore, self.aggiornato, self.serratura = None, False, threading.Lock()
        self.barra = u.RegisterWindowMessageW("TaskbarCreated")   # Esplora risorse ripartito: rimetto l'icona
        self.proc = PROC(self.messaggio)
        istanza = k.GetModuleHandleW(None)
        classe = Classe(proc=self.proc, istanza=istanza, nome=FIRMA)
        u.RegisterClassW(ctypes.byref(classe))
        self.h = u.CreateWindowExW(0, FIRMA, FIRMA, 0, 0, 0, 0, 0, None, None, istanza, None)
        lato = u.GetSystemMetrics(49)
        self.icona = Avviso(cbSize=ctypes.sizeof(Avviso), hWnd=self.h, uID=1, uFlags=7, uCallbackMessage=ICONA,
                            hIcon=u.LoadImageW(None, str(CARTELLA / "programma" / "pellazbot.ico"), 1, lato, lato, 0x10), szTip=f"{NOME}: si sta accendendo")
        sh.Shell_NotifyIconW(0, ctypes.byref(self.icona))

    def scrivi(self, stato: str, titolo: str = "", testo: str = "") -> None:
        self.icona.szTip, self.icona.szInfoTitle, self.icona.szInfo = f"{NOME}: {stato}", titolo, testo
        self.icona.uFlags = 7 | (0x10 if testo else 0)
        sh.Shell_NotifyIconW(1, ctypes.byref(self.icona))

    def accendi(self, cerca: bool = True) -> None:
        def lavoro():
            self.aggiornato = cerca and aggiorna.prova(CARTELLA)   # prima del motore: non cambia mai niente mentre lavora
            try:
                with self.serratura:
                    if not self.chiudo:
                        self.avvia_motore()
            except OSError as e:
                self.ultime.append(str(e))
            if self.motore:
                self.ascolta()
            u.PostMessageW(self.h, FINITO, 0, 0)
        threading.Thread(target=lavoro, daemon=True).start()

    def cerca_ancora(self) -> None:
        try:
            if aggiorna.nuova(CARTELLA):
                u.PostMessageW(self.h, NUOVO, 0, 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    def avvia_motore(self) -> None:
        self.motore = subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), "-u", "hud.py", "--programma"], cwd=CARTELLA, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                       env={**os.environ, "PYTHONUTF8": "1"}, creationflags=subprocess.CREATE_NO_WINDOW)

    def ascolta(self) -> None:
        for riga in self.motore.stdout:
            if riga.startswith("PRONTO http://127.0.0.1:"):
                self.indirizzo = riga[7:].strip()
                u.PostMessageW(self.h, PRONTO, 0, 0)
            elif riga.strip():
                self.ultime.append(riga.strip())
        self.motore.wait()

    def mostra(self) -> None:
        if self.chiudo:
            return self.scrivi("si sta spegnendo", NOME, "Si sta spegnendo. Riaprilo tra poco.")
        if not self.indirizzo:
            return
        h = finestra_hud()
        if h:
            if u.IsIconic(h):
                u.ShowWindow(h, 9)
            u.SetForegroundWindow(h)
            return
        for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")):
            edge = Path(base) / r"Microsoft\Edge\Application\msedge.exe"
            if base and edge.exists():
                subprocess.Popen([str(edge), f"--app={self.indirizzo}", "--window-size=1440,900"])
                return
        os.startfile(self.indirizzo)

    def spegni(self) -> None:
        if self.chiudo:
            return
        self.chiudo = True
        self.scrivi("si sta spegnendo", f"{NOME} si spegne", "Se c'è un ordine già iniziato, prima lo porto a termine.")
        if h := finestra_hud():
            u.PostMessageW(h, WM_CLOSE, 0, 0)
        with self.serratura:
            if self.motore:
                try:
                    self.motore.stdin.close()   # è il segnale che hud.py aspetta
                except OSError:
                    pass
        u.SetTimer(self.h, 1, ATTESA_CHIUSURA * 1000, None)

    def finito(self) -> None:
        if self.aggiornato and not self.indirizzo and not self.chiudo:   # la versione nuova non si accende
            aggiorna.torna(CARTELLA)
            self.motore = None
            self.ultime.clear()
            return self.accendi(cerca=False)
        sh.Shell_NotifyIconW(2, ctypes.byref(self.icona))
        if not self.chiudo:
            errore(NOME + (" si è spento da solo: non sta più controllando i prodotti." if self.indirizzo else " non si è acceso.") + "\n\n" + "\n".join(self.ultime))
        u.PostQuitMessage(0)

    def menu(self) -> None:
        m, dove = u.CreatePopupMenu(), w.POINT()
        u.AppendMenuW(m, 0, 1, f"Apri {NOME}")
        u.AppendMenuW(m, 0, 2, "Spegni")
        u.SetMenuDefaultItem(m, 1, 0)
        u.GetCursorPos(ctypes.byref(dove))
        u.SetForegroundWindow(self.h)   # altrimenti il menu non si chiude cliccando altrove
        scelta = u.TrackPopupMenu(m, 0x100 | 0x2, dove.x, dove.y, 0, self.h, None)
        u.DestroyMenu(m)
        if scelta:
            (self.mostra if scelta == 1 else self.spegni)()

    def messaggio(self, h, msg, wp, lp):
        if msg == ICONA:
            if lp in (WM_LBUTTONUP, WM_CLIC_AVVISO):
                self.mostra()
            elif lp == WM_RBUTTONUP:
                self.menu()
        elif msg == MOSTRA:
            self.mostra()
        elif msg == SPEGNI:
            self.spegni()
        elif msg == PRONTO and not self.chiudo:
            u.SetTimer(self.h, 2, CERCA_OGNI * 1000, None)
            self.scrivi("acceso", f"{NOME} è " + ("aggiornato e acceso" if self.aggiornato else "acceso"), "Se chiudi la finestra continua a lavorare. Per riaprirlo o spegnerlo usa questa icona vicino all'orologio.")
            self.mostra()
        elif msg == FINITO:
            self.finito()
        elif msg == NUOVO and not self.chiudo:
            self.scrivi("c'è un aggiornamento", "Aggiornamento pronto", f"Per installarlo spegni {NOME} da questa icona e riaprilo.")
        elif msg == WM_TIMER and wp == 2:
            threading.Thread(target=self.cerca_ancora, daemon=True).start()
        elif msg == WM_TIMER:   # non si è spento in tempo
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.motore.pid)], creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)
        elif msg == self.barra:
            sh.Shell_NotifyIconW(0, ctypes.byref(self.icona))
        else:
            return u.DefWindowProcW(h, msg, wp, lp)
        return 0


def main() -> int:
    u.SetProcessDPIAware()
    spegni = "--esci" in sys.argv
    unico = k.CreateMutexW(None, True, FIRMA)
    if ctypes.get_last_error() == 183:   # è già acceso: riapro la sua finestra
        if h := u.FindWindowW(FIRMA, None):
            chi = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(chi))
            u.AllowSetForegroundWindow(chi)
            u.PostMessageW(h, SPEGNI if spegni else MOSTRA, 0, 0)
        return 0
    if spegni:
        return 0
    p = Programma()
    p.accendi()
    m = w.MSG()
    while u.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
        u.DispatchMessageW(ctypes.byref(m))
    del unico
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        sys.exit(errore(f"{NOME} non si è acceso.\n\n{type(e).__name__}: {e}"))
