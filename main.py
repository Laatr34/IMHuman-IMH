#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IMHuman — prototype de navigation « humaine » sur le fil Instagram d'un compte réel.

- Défile le fil d'accueil (/) par petits incréments irréguliers, avec des pauses de 3 à 10 s.
- Aime aléatoirement ~20-30 % des publications rencontrées (jamais toutes).
- Ne commente pas, ne publie pas, ne s'abonne pas (aucun code de ce type dans ce fichier).
- S'arrête proprement : durée aléatoire 15-25 min, 15-20 likes, plafond quotidien,
  vérification de sécurité Instagram (arrêt immédiat), Ctrl+C.
- Objectif prioritaire : RAM < 500 Mo (options navigateur sobres, rechargement périodique,
  aucun historique de posts en mémoire, dashboard Tkinter).

Utilise le compte Instagram déjà connecté dans le navigateur choisi sur la machine.
"""

import argparse
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path

# Navigateur configurable (Brave/Chrome/Chromium/Firefox).

PWError = Exception
PWTimeout = Exception
sync_playwright = None

def _load_playwright():
    global PWError, PWTimeout, sync_playwright
    if sync_playwright is not None:
        return
    from playwright.sync_api import Error as _PWError
    from playwright.sync_api import TimeoutError as _PWTimeout
    from playwright.sync_api import sync_playwright as _sync_playwright
    PWError = _PWError
    PWTimeout = _PWTimeout
    sync_playwright = _sync_playwright

# --------------------------------------------------------------------------- #
# Constantes modifiables
# --------------------------------------------------------------------------- #
BASE_URL = "https://www.instagram.com"
PROFIL_DIR = Path("./instagram_profile")      # ancien profil (compat)
STATS_FILE = Path("./stats_instagram.json")   # historique + compteur quotidien
CONFIG_FILE = Path("./config_instagram.json")  # configuration utilisateur
SESSION_DIR = Path("./browser_session_profile")  # profil navigateur dédié à l'app

PLAFOND_QUOTIDIEN = 40

TAUX_LIKE = (0.20, 0.30)
DUREE_MAX_MIN = (15, 25)
CIBLE_LIKES = (15, 20)
PAUSE_LECTURE = (3.0, 10.0)
RELOAD_TOUTES_S = 10 * 60
VIEWPORT = {"width": 1024, "height": 768}
BLOQUER_MEDIAS = True

ARGS_NAVIGATEUR = [
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--mute-audio",
    "--disable-extensions",
    "--disable-blink-features=AutomationControlled",
    "--disable-software-rasterizer",
    "--js-flags=--max-old-space-size=256",
    "--disk-cache-size=67108864",
    "--disable-quic",
    "--no-first-run",
    "--no-default-browser-check",
]
if hasattr(os, "geteuid") and os.geteuid() == 0:
    ARGS_NAVIGATEUR.append("--no-sandbox")

NAVIGATEURS_SUPPORTES = ("brave", "chrome", "chromium", "firefox")

def _defaut_navigateur() -> str:
    for n in ("brave", "chrome", "chromium", "firefox"):
        try:
            trouver_navigateur(n)
            return n
        except Exception:
            continue
    return "brave"


# --------------------------------------------------------------------------- #
# Table des libellés aria-label par langue (français + anglais minimum)
# Chaque entrée liste les variantes d'apostrophe (’ typographique et ').
# --------------------------------------------------------------------------- #
LIBELLES = {
    "fr": {
        "like": ["J’aime", "J'aime"],
        "unlike": ["Je n’aime plus", "Je n'aime plus"],
    },
    "en": {
        "like": ["Like"],
        "unlike": ["Unlike"],
    },
}

# Boutons de pop-ups à refuser/fermer (toutes langues confondues, texte exact, insensible à la casse).
# On ne clique QUE sur des refus/fermetures, jamais « Activer », « S'abonner », etc.
TEXTES_POPUPS = [
    "Pas maintenant", "Plus tard", "Not now", "Not Now",                       # notifications, etc.
    "Refuser les cookies facultatifs", "Decline optional cookies",             # cookies
    "Autoriser uniquement les cookies essentiels", "Only allow essential cookies",
]

# Motifs d'URL / sélecteurs signalant une vérification de sécurité (on NE tente PAS de contourner)
MOTIFS_URL_VERIF = ("/challenge", "/auth_platform", "/accounts/suspended",
                    "/accounts/disabled", "/accounts/login/two_factor", "checkpoint", "recaptcha")
SELECTEURS_VERIF = ('input[name="security_code"]', 'input[name="verificationCode"]',
                    'input[name="confirmationCode"]')

# --------------------------------------------------------------------------- #
# État partagé minimal (seuls compteurs conservés en mémoire)
# --------------------------------------------------------------------------- #
ETAT = {"likes": 0, "scrolls": 0, "likes_consecutifs": 0, "cooldown_posts": 0, "debut": time.monotonic(), "fin": None, "fini": False}


class VerificationRequise(Exception):
    """Instagram demande un code / un défi de sécurité : arrêt immédiat."""


class SessionExpiree(Exception):
    """La session n'est plus connectée."""


# --------------------------------------------------------------------------- #
# Utilitaires
# --------------------------------------------------------------------------- #
def temps_ecoule() -> float:
    return (ETAT["fin"] or time.monotonic()) - ETAT["debut"]


def fmt_duree(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60:02d}m{sec % 60:02d}s"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def log_progression() -> None:
    """Format exigé : [HH:MM:SS] Scroll... | Likes effectués : N | Temps écoulé : MMmSSs"""
    log(f"Scroll... | Likes effectués : {ETAT['likes']} | Temps écoulé : {fmt_duree(temps_ecoule())}")


def selecteur_aria(libelles: list, racine: str = "") -> str:
    """Construit un sélecteur CSS pour le bouton cliquable contenant un svg à aria-label donné."""
    parts = []
    for lib in libelles:
        svg = f'svg[aria-label="{lib}"]'
        parts.append(f'[role="button"]:has({svg})')
        parts.append(f'button:has({svg})')
    return ", ".join(parts)


def selecteur_icone(libelles: list) -> str:
    return ", ".join(f'svg[aria-label="{lib}"]' for lib in libelles)


# --------------------------------------------------------------------------- #
# Statistiques JSON (écrites UNIQUEMENT en fin de session)
# --------------------------------------------------------------------------- #
def charger_stats() -> dict:
    vide = {"quotidien": {"date": "", "likes": 0}, "historique": []}
    if not STATS_FILE.exists():
        return vide
    try:
        data = json.loads(STATS_FILE.read_text(encoding="utf-8"))
        data.setdefault("quotidien", vide["quotidien"])
        data.setdefault("historique", [])
        return data
    except (json.JSONDecodeError, OSError):
        # Fichier corrompu : on le conserve en .bak plutôt que de perdre l'historique
        try:
            shutil.copy(STATS_FILE, STATS_FILE.with_suffix(".json.bak"))
        except OSError:
            pass
        return vide


def likes_du_jour(stats: dict) -> int:
    q = stats.get("quotidien", {})
    return q.get("likes", 0) if q.get("date") == date.today().isoformat() else 0


def scrolls_du_jour(stats: dict) -> int:
    q = stats.get("quotidien", {})
    return q.get("scrolls", 0) if q.get("date") == date.today().isoformat() else 0


def sauver_stats(stats: dict, motif: str, dry_run: bool) -> None:
    """Ajoute la session à l'historique (sans l'écraser) et met à jour les compteurs quotidiens."""
    today = date.today().isoformat()
    likes_jour = likes_du_jour(stats)
    scrolls_jour = scrolls_du_jour(stats)
    if not dry_run:
        stats["quotidien"] = {
            "date": today,
            "likes": likes_jour + ETAT["likes"],
            "scrolls": scrolls_jour + ETAT["scrolls"],
        }
    stats["historique"].append({
        "date": datetime.now().isoformat(timespec="seconds"),
        "likes": ETAT["likes"],
        "duree_s": int(temps_ecoule()),
        "scrolls": ETAT["scrolls"],
        "dry_run": dry_run,
        "motif_arret": motif,
    })
    tmp = STATS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATS_FILE)  # écriture atomique : pas de fichier à moitié écrit
    log(f"Statistiques enregistrées dans {STATS_FILE}")


# --------------------------------------------------------------------------- #
# Panneau Tkinter (facultatif, minimal)
# --------------------------------------------------------------------------- #
def lancer_panel() -> None:
    """Petit tableau de bord Tkinter dans un thread dédié."""
    def run():
        try:
            import tkinter as tk
        except ImportError:
            log("Tkinter indisponible (installer python3-tk / tk) : panneau désactivé.")
            return
        try:
            root = tk.Tk()
        except Exception as e:  # pas d'affichage (SSH sans X) par ex.
            log(f"Panneau impossible (pas d'affichage ?) : {e}")
            return
        root.title("IMHuman - Dashboard")
        root.geometry("320x180")
        root.resizable(False, False)
        root.configure(bg="#1f1f24")

        header = tk.Frame(root, bg="#1f1f24")
        header.pack(fill="x", padx=12, pady=(10, 6))
        _dessiner_logo_imh(header, tk, size=46, bg="#1f1f24").pack(side="left", padx=(0, 10))
        titles = tk.Frame(header, bg="#1f1f24")
        titles.pack(side="left")
        tk.Label(titles, text="IMHuman", bg="#1f1f24", fg="white", font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
        tk.Label(titles, text="Session Instagram", bg="#1f1f24", fg="#b8b8c2", font=("TkDefaultFont", 9)).pack(anchor="w")

        card = tk.Frame(root, bg="#2a2a31", bd=0, highlightthickness=0)
        card.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        txt = tk.StringVar()
        tk.Label(card, textvariable=txt, justify="left", bg="#2a2a31", fg="#f2f2f2", font=("TkDefaultFont", 10)).pack(anchor="w", padx=12, pady=12)

        def maj():
            fin = " (terminé)" if ETAT["fini"] else ""
            txt.set(f"Likes effectués : {ETAT['likes']}\n"
                    f"Temps écoulé : {fmt_duree(temps_ecoule())}\n"
                    f"Scrolls : {ETAT['scrolls']}{fin}")
            root.after(1000, maj)
        maj()
        root.mainloop()

    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- #
# Lancement de Brave
# --------------------------------------------------------------------------- #
JS_WEBDRIVER = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"


def appliquer_stealth(ctx, page) -> None:
    """playwright-stealth si disponible (API v2 puis v1) ; sinon les arguments de lancement suffisent."""
    ctx.add_init_script(JS_WEBDRIVER)
    try:
        from playwright_stealth import Stealth  # API v2
        Stealth().apply_stealth_sync(ctx)
        return
    except ImportError:
        pass
    except Exception as e:
        log(f"playwright-stealth (v2) ignoré : {e}")
    try:
        from playwright_stealth import stealth_sync  # API v1
        stealth_sync(page)
    except ImportError:
        log("playwright-stealth absent : camouflage par arguments de lancement uniquement.")
    except Exception as e:
        log(f"playwright-stealth (v1) ignoré : {e}")


def _candidats_exec(navigateur: str) -> list[str]:
    n = (navigateur or "brave").lower()
    mapping = {
        "brave": ["brave-browser", "brave", "brave-browser-stable"],
        "chrome": ["google-chrome-stable", "google-chrome", "chrome"],
        "chromium": ["chromium-browser", "chromium"],
        "firefox": ["firefox"],
    }
    noms = mapping.get(n, [n])
    chemins = []
    for nom in noms:
        p = shutil.which(nom)
        if p:
            chemins.append(p)
    extra = {
        "brave": ["/usr/bin/brave-browser", "/usr/bin/brave", "/snap/bin/brave", "/opt/brave.com/brave/brave-browser"],
        "chrome": ["/usr/bin/google-chrome-stable", "/usr/bin/google-chrome", "/opt/google/chrome/google-chrome"],
        "chromium": ["/usr/bin/chromium-browser", "/usr/bin/chromium", "/snap/bin/chromium"],
        "firefox": ["/usr/bin/firefox", "/snap/bin/firefox"],
    }.get(n, [])
    for c in extra:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            chemins.append(c)
    vus = set(); out = []
    for c in chemins:
        if c not in vus:
            vus.add(c); out.append(c)
    return out


def trouver_navigateur(navigateur: str) -> str:
    chemins = _candidats_exec(navigateur)
    if chemins:
        return chemins[0]
    raise FileNotFoundError(navigateur)


def navigateur_installe(navigateur: str) -> bool:
    try:
        trouver_navigateur(navigateur)
        return True
    except Exception:
        return False


def navigateur_user_data_dir_defaut(navigateur: str) -> Path:
    n = (navigateur or "brave").lower()
    home = Path.home()
    candidats = {
        "brave": [home/".config/BraveSoftware/Brave-Browser", home/".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser", home/"snap/brave/current/.config/BraveSoftware/Brave-Browser"],
        "chrome": [home/".config/google-chrome", home/".var/app/com.google.Chrome/config/google-chrome", home/"snap/google-chrome/current/.config/google-chrome"],
        "chromium": [home/".config/chromium", home/".var/app/org.chromium.Chromium/config/chromium", home/"snap/chromium/common/chromium"],
        "firefox": [home/".mozilla/firefox", home/".var/app/org.mozilla.firefox/.mozilla/firefox", home/"snap/firefox/common/.mozilla/firefox"],
    }.get(n, [home/".config"/n])
    for p in candidats:
        if p.exists():
            return p
    return candidats[0]


def _lire_profile_firefox_defaut(user_data_dir: Path) -> Path | None:
    ini = user_data_dir / "profiles.ini"
    if not ini.exists():
        return None
    try:
        txt = ini.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    sections = []; cur = {"name":"","path":"","default":False}
    for line in txt.splitlines():
        line=line.strip()
        if line.startswith("[") and line.endswith("]"):
            if cur["name"]: sections.append(cur)
            cur={"name":line[1:-1],"path":"","default":False}
        elif "=" in line:
            k,v=line.split("=",1)
            if k.strip()=="Path": cur["path"]=v.strip()
            if k.strip()=="Default" and v.strip()=="1": cur["default"]=True
    if cur["name"]: sections.append(cur)
    for s in sections:
        if s["default"] and s["path"]:
            p = user_data_dir / s["path"]
            if p.exists(): return p
    for s in sections:
        if s["path"]:
            p = user_data_dir / s["path"]
            if p.exists(): return p
    return None


def _copier_profil_session(src_user_data: Path, profile_directory: str, dst_user_data: Path, navigateur: str) -> None:
    n = (navigateur or "brave").lower()
    if n == "firefox":
        src = _lire_profile_firefox_defaut(src_user_data)
        dst = dst_user_data / "profile"
        if not src or not src.exists():
            return
        dst.mkdir(parents=True, exist_ok=True)
        for nom in ("cookies.sqlite", "cookies.sqlite-wal", "logins.json", "key4.db", "cert9.db", "prefs.js", "storage.sqlite"):
            s = src / nom
            if s.is_file():
                try: shutil.copy2(s, dst/nom)
                except OSError: pass
        for nom in ("storage", "sessionstore-backups"):
            s = src / nom
            if s.is_dir():
                try: shutil.copytree(s, dst/nom, dirs_exist_ok=True)
                except OSError: pass
        return
    src = src_user_data / profile_directory
    dst = dst_user_data / profile_directory
    if not src.exists():
        return
    dst.mkdir(parents=True, exist_ok=True)
    noms = {"Cookies","Cookies-journal","Login Data","Login Data-journal","Web Data","Web Data-journal","Preferences","Secure Preferences","Network Persistent State","Extension Cookies","Extension Cookies-journal"}
    for nom in noms:
        s = src / nom
        if s.is_file():
            try: shutil.copy2(s, dst / nom)
            except OSError: pass
    for nom in ("Network","Local Storage","Session Storage","IndexedDB","Service Worker","Storage"):
        s = src / nom
        if s.is_dir():
            try: shutil.copytree(s, dst/nom, dirs_exist_ok=True)
            except OSError: pass
    ls = src_user_data / "Local State"
    if ls.is_file():
        try: shutil.copy2(ls, dst_user_data / "Local State")
        except OSError: pass


def lancer_navigateur(pw, navigateur: str, headless: bool, user_data_dir: Path, profile_directory: str | None = None):
    n = (navigateur or "brave").lower()
    executable = trouver_navigateur(n)
    args = list(ARGS_NAVIGATEUR)
    if profile_directory and n != "firefox":
        args.append(f"--profile-directory={profile_directory}")
    try:
        if n == "firefox":
            ctx = pw.firefox.launch_persistent_context(
                str(user_data_dir), executable_path=executable, headless=headless, viewport=VIEWPORT, args=["-no-remote"],
            )
        else:
            ctx = pw.chromium.launch_persistent_context(
                str(user_data_dir), executable_path=executable, headless=headless, viewport=VIEWPORT,
                args=args, ignore_default_args=["--enable-automation"], service_workers="block",
            )
    except PWError as e:
        msg = str(e)
        if "ProcessSingleton" in msg or "profile is already in use" in msg.lower() or "existing browser" in msg.lower():
            raise SystemExit(f"Impossible d'utiliser le profil {n} ({user_data_dir}) : déjà ouvert. L'app utilise une session dédiée.")
        raise SystemExit(f"Impossible de lancer {n} ({executable}) : {e}")
    ctx.set_default_navigation_timeout(60000)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if n != "firefox":
        appliquer_stealth(ctx, page)
        if BLOQUER_MEDIAS:
            def _filtrer_requete(route):
                req = route.request
                if req.resource_type in ("media", "font"):
                    return route.abort()
                if req.resource_type == "image":
                    url = req.url.lower()
                    if any(h in url for h in ("instagram", "fbcdn.net", "cdninstagram", "facebook")):
                        return route.continue_()
                    return route.abort()
                return route.continue_()
            ctx.route("**/*", _filtrer_requete)
    page.set_default_timeout(20000)
    return ctx, page

# --------------------------------------------------------------------------- #
# Détection de connexion / vérification de sécurité / pop-ups (fonctions séparées)
# --------------------------------------------------------------------------- #
def est_connecte(page) -> bool:
    """Vrai uniquement si une session Instagram connectée est détectée."""
    try:
        url = page.url.lower()
        if any(x in url for x in ("/accounts/login", "/accounts/signup", "/accounts/onetap")):
            return False
        # Formulaire de connexion visible => non connecté
        if page.locator('input[name="username"], input[name="password"], input[name="email"], input[name="pass"]').count() > 0:
            # peut exister caché; vérifier visibilité
            for sel in ('input[name="username"]', 'input[name="password"]', 'input[name="email"]', 'input[name="pass"]'):
                loc = page.locator(sel).first
                if loc.count() > 0:
                    try:
                        if loc.is_visible():
                            return False
                    except PWError:
                        return False
        # Indicateurs positifs d'une session active (nav / actions réservées aux connectés)
        indicateurs = [
            'a[href*="/direct/inbox"]',
            'a[href="/explore/"]',
            'svg[aria-label="Home"]', 'svg[aria-label="Accueil"]',
            'svg[aria-label="Search"]', 'svg[aria-label="Recherche"]',
            'svg[aria-label="Explore"]', 'svg[aria-label="Découvrir"]',
            'svg[aria-label="New post"]', 'svg[aria-label="Nouvelle publication"]',
            'svg[aria-label="Messenger"]', 'svg[aria-label="Direct"]',
            'svg[aria-label="Notifications"]',
            'img[alt*="profile picture"]', 'img[alt*="photo de profil"]',
            'span[role="link"] img[alt*="profile"]',
        ]
        for sel in indicateurs:
            if page.locator(sel).count() > 0:
                return True
        # Feed visible sans formulaire de login : session probablement active
        if page.url.rstrip("/").endswith("instagram.com") and page.locator("article").count() > 0:
            return True
        # Par défaut : non connecté (évite de lancer le bot sans compte réel)
        return False
    except PWError:
        return False


def detecter_verification(page) -> bool:
    """Vrai si Instagram demande un code e-mail / un défi de sécurité (non contournable)."""
    try:
        url = page.url.lower()
        if any(m in url for m in MOTIFS_URL_VERIF):
            return True
        # Ne pas confondre la page de login normale avec une vérification
        if "/accounts/login" in url:
            return False
        # Sélecteurs à valider sur l'interface réelle
        return any(page.locator(s).count() > 0 for s in SELECTEURS_VERIF)
    except PWError:
        return False


def gerer_popups(page) -> None:
    """Ferme les pop-ups courants (notifications, cookies) ; sans effet ni attente s'il n'y en a pas."""
    # Libellés des boutons à valider sur l'interface réelle
    motif = re.compile("^(" + "|".join(re.escape(t) for t in TEXTES_POPUPS) + ")$", re.I)
    try:
        bouton = page.get_by_role("button", name=motif)
        if bouton.count() > 0:
            bouton.first.click(timeout=2000)
            log("Pop-up fermé.")
            page.wait_for_timeout(random.randint(500, 1200))
    except PWError:
        pass  # pop-up disparu entre-temps : on ignore


def detecter_langue(page) -> str:
    """Langue de l'interface via <html lang>, sinon par sondage des aria-label connus."""
    try:
        lang = (page.evaluate("document.documentElement.lang") or "")[:2].lower()
        if lang in LIBELLES:
            return lang
        for code, lib in LIBELLES.items():  # sondage de secours (sélecteur à valider)
            if page.locator(selecteur_icone(lib["like"] + lib["unlike"])).count() > 0:
                return code
    except PWError:
        pass
    return "en"


def verifier_etat_page(page) -> None:
    if detecter_verification(page):
        raise VerificationRequise()
    if not est_connecte(page):
        raise SessionExpiree()


# --------------------------------------------------------------------------- #
# Connexion
# --------------------------------------------------------------------------- #
def aller_accueil(page) -> None:
    page.goto(BASE_URL + "/", wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_selector(
            'article, input[name="username"], input[name="email"], input[name="password"], '
            'a[href*="/direct/inbox"], svg[aria-label="Home"], svg[aria-label="Accueil"]',
            timeout=15000,
        )
    except PWTimeout:
        pass
    page.wait_for_timeout(random.randint(2000, 3500))
    gerer_popups(page)
    page.wait_for_timeout(random.randint(500, 1200))


def demander_connexion_manuelle(navigateur: str) -> None:
    raise SystemExit(
        "Aucun compte Instagram connecté trouvé.\n"
        f"→ Ouvrez {navigateur.capitalize()} manuellement, connectez-vous à Instagram, puis relancez."
    )


def _processus_navigateur_actif(user_data_dir: Path) -> bool:
    if _pids_navigateur_pour_profil(user_data_dir):
        return True
    lock = user_data_dir / "SingletonLock"
    if lock.is_symlink():
        try:
            cible = os.readlink(lock)
            pid = int(str(cible).rsplit("-", 1)[-1])
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="ignore").lower()
            if pid > 0 and Path(f"/proc/{pid}").exists() and ("brave" in cmd or "chrome" in cmd or "chromium" in cmd):
                return True
        except Exception:
            pass
    return False


def _nettoyer_singletons_obsoletes(user_data_dir: Path) -> None:
    """Supprime les verrous Brave obsolètes si aucun processus Brave n'utilise ce profil."""
    if _processus_navigateur_actif(user_data_dir):
        return
    for nom in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
        p = user_data_dir / nom
        try:
            if p.is_symlink() or p.exists():
                p.unlink()
                log(f"Verrou navigateur obsolète supprimé: {p.name}")
        except OSError:
            pass


def _brave_profile_verrouille(user_data_dir: Path) -> bool:
    if _processus_navigateur_actif(user_data_dir):
        return True
    # Fichiers singleton présents mais aucun process navigateur: obsolètes
    _nettoyer_singletons_obsoletes(user_data_dir)
    return False


def normaliser_limite_quotidienne(val) -> int | None:
    """None = illimité."""
    if val is None:
        return None
    if isinstance(val, str):
        v = val.strip().lower()
        if v in {"undefined", "infini", "infinite", "none", "null", "illimite", "illimité", ""}:
            return None
        val = v
    try:
        n = int(val)
    except (TypeError, ValueError):
        return 40
    if n < 0:
        return None
    return n


def charger_config() -> dict:
    cfg = {
        "max_likes": 0,
        "max_scrolls": 0,
        "duree_minutes": 0,
        "max_consecutive_likes": 2,
        "only_scroll": False,
        "only_likes": False,
        "daily_like_limit": 40,
        "daily_scroll_limit": None,
        "navigateur": "brave",
        "browser_profile_directory": "Default",
        "show_window": False,
    }
    if not CONFIG_FILE.exists():
        return cfg
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in cfg.items():
                if k in data:
                    cfg[k] = data[k]
            # compat ancien nom
            if "daily_limit" in data and "daily_like_limit" not in data:
                cfg["daily_like_limit"] = data["daily_limit"]
    except (OSError, json.JSONDecodeError):
        pass
    cfg["daily_like_limit"] = normaliser_limite_quotidienne(cfg.get("daily_like_limit", 40))
    dsl = cfg.get("daily_scroll_limit", None)
    if dsl is None or (isinstance(dsl, str) and dsl.strip().lower() in {"undefined", "infini", "infinite", "none", "null", "illimite", "illimité", ""}):
        cfg["daily_scroll_limit"] = None
    else:
        try:
            cfg["daily_scroll_limit"] = max(0, int(dsl))
        except (TypeError, ValueError):
            cfg["daily_scroll_limit"] = None
    nav = str(cfg.get("navigateur", "brave") or "brave").lower()
    cfg["navigateur"] = nav if nav in NAVIGATEURS_SUPPORTES else "brave"
    cfg["browser_profile_directory"] = str(cfg.get("browser_profile_directory", "Default") or "Default")
    cfg["show_window"] = bool(cfg.get("show_window", False))
    return cfg


def sauver_config(cfg: dict) -> None:
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def _dessiner_logo_imh(parent, tk_module, size=56, bg="#1f1f24"):
    c = tk_module.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)
    c.create_oval(4, 4, size - 4, size - 4, fill="#E1306C", outline="#F77737", width=2)
    c.create_text(size // 2, size // 2, text="IMH", fill="white", font=("TkDefaultFont", 14, "bold"))
    return c


def ouvrir_config_gui() -> dict | None:
    return ouvrir_dashboard(page_initiale="config")

def _detecter_navigateurs_disponibles() -> list[str]:
    dispos = [n for n in NAVIGATEURS_SUPPORTES if navigateur_installe(n)]
    return dispos or ["brave"]


def _installer_dependances_runtime(log_cb=print) -> None:
    """Installe playwright si manquant (utile en mode source)."""
    try:
        import playwright  # noqa: F401
        return
    except Exception:
        pass
    log_cb("Installation des dépendances Python (playwright)...")
    cmd = [sys.executable, "-m", "pip", "install", "playwright", "playwright-stealth"]
    subprocess.run(cmd, check=False)
    try:
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium", "firefox"], check=False)
    except Exception:
        pass


def ouvrir_dashboard(page_initiale: str = "dashboard") -> dict | None:
    cfg = charger_config()
    try:
        import tkinter as tk
        from tkinter import ttk, messagebox
    except Exception as e:
        raise SystemExit(f"Tkinter indisponible: {e}")

    result = {"cfg": None}
    root = tk.Tk()
    root.title("IMHuman")
    root.geometry("980x640")
    root.minsize(900, 580)
    root.configure(bg="#111318")

    style = ttk.Style(root)
    try: style.theme_use("clam")
    except Exception: pass
    style.configure("TFrame", background="#111318")
    style.configure("Sidebar.TFrame", background="#181c22")
    style.configure("Card.TFrame", background="#1d232c")
    style.configure("TLabel", background="#1d232c", foreground="#e8e8ea")
    style.configure("Sidebar.TLabel", background="#181c22", foreground="#e8e8ea")
    style.configure("Header.TLabel", background="#111318", foreground="#ffffff", font=("TkDefaultFont", 16, "bold"))
    style.configure("Sub.TLabel", background="#111318", foreground="#aab2bf", font=("TkDefaultFont", 10))
    style.configure("CardTitle.TLabel", background="#1d232c", foreground="#ffffff", font=("TkDefaultFont", 12, "bold"))
    style.configure("TButton", padding=8)
    style.configure("Accent.TButton", padding=8)

    state = {"page": page_initiale, "running": False, "thread": None}

    sidebar = ttk.Frame(root, style="Sidebar.TFrame", padding=14)
    sidebar.pack(side="left", fill="y")
    content = ttk.Frame(root, style="TFrame", padding=16)
    content.pack(side="right", fill="both", expand=True)

    logo = _dessiner_logo_imh(sidebar, tk, size=54, bg="#181c22")
    logo.pack(anchor="w", pady=(0, 8))
    ttk.Label(sidebar, text="IMHuman", style="Sidebar.TLabel", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
    ttk.Label(sidebar, text="Instagram automation", style="Sidebar.TLabel", foreground="#aab2bf").pack(anchor="w", pady=(0, 18))

    pages = {}
    nav_buttons = {}

    def show_page(name):
        state["page"] = name
        for k, f in pages.items():
            f.pack_forget()
        pages[name].pack(fill="both", expand=True)
        refresh_dashboard()

    def nav_btn(text, name):
        b = ttk.Button(sidebar, text=text, command=lambda n=name: show_page(n))
        b.pack(fill="x", pady=4)
        nav_buttons[name] = b
        return b

    # pages
    dash_page = ttk.Frame(content, style="TFrame")
    stats_page = ttk.Frame(content, style="TFrame")
    config_page = ttk.Frame(content, style="TFrame")
    logs_page = ttk.Frame(content, style="TFrame")
    about_page = ttk.Frame(content, style="TFrame")
    for k,v in [("dashboard",dash_page),("stats",stats_page),("config",config_page),("logs",logs_page),("about",about_page)]:
        pages[k]=v

    ttk.Label(content, text="Tableau de bord IMHuman", style="Header.TLabel").pack(anchor="w")
    ttk.Label(content, text="Choisis le navigateur, configure, puis lance. L'app utilise ta session locale.", style="Sub.TLabel").pack(anchor="w", pady=(2,12))

    # dashboard
    cards = ttk.Frame(dash_page, style="TFrame")
    cards.pack(fill="x")
    card1 = ttk.Frame(cards, style="Card.TFrame", padding=14); card1.pack(side="left", fill="x", expand=True, padx=(0,8))
    card2 = ttk.Frame(cards, style="Card.TFrame", padding=14); card2.pack(side="left", fill="x", expand=True, padx=8)
    card3 = ttk.Frame(cards, style="Card.TFrame", padding=14); card3.pack(side="left", fill="x", expand=True, padx=(8,0))
    ttk.Label(card1, text="Statut", style="CardTitle.TLabel").pack(anchor="w")
    status_var = tk.StringVar(value="Prêt")
    ttk.Label(card1, textvariable=status_var).pack(anchor="w", pady=(8,0))
    ttk.Label(card2, text="Aujourd'hui", style="CardTitle.TLabel").pack(anchor="w")
    today_var = tk.StringVar(value="-")
    ttk.Label(card2, textvariable=today_var).pack(anchor="w", pady=(8,0))
    ttk.Label(card3, text="Navigateur", style="CardTitle.TLabel").pack(anchor="w")
    browser_var = tk.StringVar(value=str(cfg.get("navigateur","brave")))
    ttk.Label(card3, textvariable=browser_var).pack(anchor="w", pady=(8,0))

    action = ttk.Frame(dash_page, style="Card.TFrame", padding=14)
    action.pack(fill="x", pady=12)
    ttk.Label(action, text="Contrôle", style="CardTitle.TLabel").pack(anchor="w")
    btn_row = ttk.Frame(action, style="Card.TFrame")
    btn_row.pack(anchor="w", pady=(10,0))

    # logs area
    log_card = ttk.Frame(dash_page, style="Card.TFrame", padding=12)
    log_card.pack(fill="both", expand=True)
    ttk.Label(log_card, text="Logs", style="CardTitle.TLabel").pack(anchor="w")
    log_text = tk.Text(log_card, height=14, bg="#0f1217", fg="#d8dee9", insertbackground="#fff", relief="flat", wrap="word")
    log_text.pack(fill="both", expand=True, pady=(8,0))
    log_text.configure(state="disabled")

    # logs page mirror
    logs_card = ttk.Frame(logs_page, style="Card.TFrame", padding=12)
    logs_card.pack(fill="both", expand=True)
    ttk.Label(logs_card, text="Logs", style="CardTitle.TLabel").pack(anchor="w")
    log_text2 = tk.Text(logs_card, bg="#0f1217", fg="#d8dee9", insertbackground="#fff", relief="flat", wrap="word")
    log_text2.pack(fill="both", expand=True, pady=(8,0))
    log_text2.configure(state="disabled")

    def ui_log(msg):
        def _append():
            for w in (log_text, log_text2):
                w.configure(state="normal")
                w.insert("end", msg + "\n")
                w.see("end")
                w.configure(state="disabled")
        try:
            root.after(0, _append)
        except Exception:
            pass

    # config vars
    v_likes = tk.StringVar(value=str(cfg.get("max_likes", 0)))
    v_scrolls = tk.StringVar(value=str(cfg.get("max_scrolls", 0)))
    v_duree = tk.StringVar(value=str(cfg.get("duree_minutes", 0)))
    v_cons = tk.StringVar(value=str(cfg.get("max_consecutive_likes", 2)))
    v_daily_likes = tk.StringVar(value=("undefined" if cfg.get("daily_like_limit") is None else str(cfg.get("daily_like_limit", 40))))
    v_daily_scrolls = tk.StringVar(value=("undefined" if cfg.get("daily_scroll_limit") is None else str(cfg.get("daily_scroll_limit", 0))))
    v_mode = tk.StringVar(value="scroll" if cfg.get("only_scroll") else ("likes" if cfg.get("only_likes") else "mix"))
    v_browser = tk.StringVar(value=str(cfg.get("navigateur", "brave")))
    v_profile = tk.StringVar(value=str(cfg.get("browser_profile_directory", "Default")))
    v_show = tk.BooleanVar(value=bool(cfg.get("show_window", False)))

    cfg_card = ttk.Frame(config_page, style="Card.TFrame", padding=16)
    cfg_card.pack(fill="x")
    ttk.Label(cfg_card, text="Configuration", style="CardTitle.TLabel").grid(row=0, column=0, sticky="w", pady=(0,10))
    champs = [
        ("Navigateur (brave/chrome/chromium/firefox)", v_browser),
        ("Profil navigateur (Default...)", v_profile),
        ("Max likes / session (0=auto)", v_likes),
        ("Max scrolls / session (0=auto)", v_scrolls),
        ("Durée minutes (0=auto)", v_duree),
        ("Likes consécutifs max", v_cons),
        ("Limite likes / jour (undefined=infini)", v_daily_likes),
        ("Limite scrolls / jour (undefined=infini)", v_daily_scrolls),
        ("Mode (mix/scroll/likes)", v_mode),
    ]
    for i,(label,var) in enumerate(champs, start=1):
        ttk.Label(cfg_card, text=label).grid(row=i, column=0, sticky="w", pady=6)
        if label.startswith("Navigateur"):
            cb = ttk.Combobox(cfg_card, textvariable=var, values=list(NAVIGATEURS_SUPPORTES), width=24)
            cb.grid(row=i, column=1, sticky="e", pady=6)
        elif label.startswith("Mode"):
            cb = ttk.Combobox(cfg_card, textvariable=var, values=["mix","scroll","likes"], width=24, state="readonly")
            cb.grid(row=i, column=1, sticky="e", pady=6)
        else:
            ttk.Entry(cfg_card, textvariable=var, width=26).grid(row=i, column=1, sticky="e", pady=6)
    ttk.Checkbutton(cfg_card, text="Afficher la fenêtre navigateur", variable=v_show).grid(row=len(champs)+1, column=0, sticky="w", pady=8)
    cfg_card.columnconfigure(0, weight=1)

    def _parse_limit(raw: str):
        t = str(raw).strip()
        if t.lower() in {"undefined","infini","infinite","none","null","illimite","illimité",""}:
            return None
        n = int(t)
        return None if n < 0 else n

    def collect_cfg():
        try:
            ml = max(0, int(v_likes.get().strip() or 0))
            ms = max(0, int(v_scrolls.get().strip() or 0))
            dm = max(0, int(v_duree.get().strip() or 0))
            mc = max(1, int(v_cons.get().strip() or 2))
            dl = _parse_limit(v_daily_likes.get())
            ds = _parse_limit(v_daily_scrolls.get())
        except ValueError:
            messagebox.showerror("Erreur", "Valeurs numériques invalides (ou utilisez undefined).")
            return None
        nav = v_browser.get().strip().lower() or "brave"
        if nav not in NAVIGATEURS_SUPPORTES:
            messagebox.showerror("Erreur", "Navigateur non supporté.")
            return None
        mode = v_mode.get()
        out = {
            "max_likes": ml, "max_scrolls": ms, "duree_minutes": dm, "max_consecutive_likes": mc,
            "daily_like_limit": dl, "daily_scroll_limit": ds,
            "only_scroll": mode == "scroll", "only_likes": mode == "likes",
            "navigateur": nav, "browser_profile_directory": v_profile.get().strip() or "Default",
            "show_window": bool(v_show.get()),
        }
        return out

    def save_cfg(show_msg=True):
        out = collect_cfg()
        if not out: return None
        sauver_config(out)
        browser_var.set(out["navigateur"])
        if show_msg:
            ui_log(f"Configuration enregistrée ({CONFIG_FILE}).")
            messagebox.showinfo("IMHuman", "Configuration enregistrée.")
        return out

    # stats page
    stats_card = ttk.Frame(stats_page, style="Card.TFrame", padding=16)
    stats_card.pack(fill="both", expand=True)
    ttk.Label(stats_card, text="Statistiques", style="CardTitle.TLabel").pack(anchor="w")
    stats_text = tk.Text(stats_card, bg="#0f1217", fg="#d8dee9", relief="flat", wrap="word")
    stats_text.pack(fill="both", expand=True, pady=(8,0))

    def refresh_dashboard():
        st = charger_stats()
        today_var.set(f"Likes: {likes_du_jour(st)} | Scrolls: {scrolls_du_jour(st)}")
        browser_var.set(v_browser.get())
        stats_text.configure(state="normal")
        stats_text.delete("1.0", "end")
        stats_text.insert("end", json.dumps(st, ensure_ascii=False, indent=2))
        stats_text.configure(state="disabled")

    # about
    about_card = ttk.Frame(about_page, style="Card.TFrame", padding=16)
    about_card.pack(fill="both", expand=True)
    ttk.Label(about_card, text="Aide / À propos", style="CardTitle.TLabel").pack(anchor="w")
    about = (
        "IMHuman ouvre une session navigateur dédiée (profil séparé) et réutilise la connexion Instagram locale.\n\n"
        "Utilisation:\n- Configure le navigateur et les limites\n- Connecte-toi à Instagram dans ce navigateur\n- Clique Démarrer\n\n"
        "Navigateurs supportés: Brave, Chrome, Chromium, Firefox (si installés).\n"
        "Limites quotidiennes: undefined = infini.\n\n"
        "Fichiers locaux: config_instagram.json, stats_instagram.json, browser_session_profile/."
    )
    ttk.Label(about_card, text=about, justify="left", wraplength=680).pack(anchor="w", pady=(10,0))

    run_holder = {"stop": False}

    def set_running(v):
        state["running"] = v
        status_var.set("En cours..." if v else "Prêt")
        start_btn.configure(state=("disabled" if v else "normal"))
        stop_btn.configure(state=("normal" if v else "disabled"))

    def run_bot():
        out = collect_cfg()
        if not out: 
            set_running(False); return
        sauver_config(out)
        # bridge logs
        orig_log = globals().get("log")
        def patched_log(msg):
            ui_log(msg)
            try:
                orig_log(msg)
            except Exception:
                pass
        globals()["log"] = patched_log
        try:
            _installer_dependances_runtime(ui_log)
            args = argparse.Namespace(
                show_window=bool(out.get("show_window")),
                panel=False,
                browser_profile_directory=out.get("browser_profile_directory","Default"),
                brave_profile_directory=out.get("browser_profile_directory","Default"),
                only_scroll=bool(out.get("only_scroll")),
                only_likes=bool(out.get("only_likes")),
                dry_run=False,
                max_likes=int(out.get("max_likes",0)),
                max_scrolls=int(out.get("max_scrolls",0)),
                duration_min=int(out.get("duree_minutes",0)),
                max_consecutive_likes=int(out.get("max_consecutive_likes",2)),
                config=False,
                navigateur=out.get("navigateur","brave"),
            )
            lancer_bot(args)
        except SystemExit as e:
            ui_log(str(e))
        except Exception as e:
            ui_log(f"Erreur: {e}")
        finally:
            globals()["log"] = orig_log
            try:
                root.after(0, refresh_dashboard)
                root.after(0, lambda: set_running(False))
            except Exception:
                pass

    def start():
        if state["running"]:
            return
        if not save_cfg(show_msg=False):
            return
        ui_log("Démarrage...")
        set_running(True)
        t = threading.Thread(target=run_bot, daemon=True)
        state["thread"] = t
        t.start()

    def stop():
        if not state["running"]:
            return
        ui_log("Arrêt demandé...")
        demander_arret_bot()

    start_btn = ttk.Button(btn_row, text="Démarrer", command=start, style="Accent.TButton")
    start_btn.pack(side="left", padx=(0,8))
    stop_btn = ttk.Button(btn_row, text="Arrêter", command=stop)
    stop_btn.pack(side="left")
    ttk.Button(btn_row, text="Enregistrer config", command=lambda: save_cfg(True)).pack(side="left", padx=8)
    ttk.Button(btn_row, text="Ouvrir dossier", command=lambda: subprocess.Popen(["xdg-open", str(Path.cwd())])).pack(side="left")

    ttk.Button(cfg_card, text="Enregistrer", command=save_cfg, style="Accent.TButton").grid(row=len(champs)+2, column=1, sticky="e", pady=(10,0))

    nav_btn("Dashboard", "dashboard")
    nav_btn("Statistiques", "stats")
    nav_btn("Configuration", "config")
    nav_btn("Logs", "logs")
    nav_btn("Aide / À propos", "about")

    ttk.Label(sidebar, text=" ", style="Sidebar.TLabel").pack(expand=True, fill="y")
    ttk.Button(sidebar, text="Quitter", command=root.destroy).pack(fill="x", pady=(8,0))

    refresh_dashboard()
    show_page(page_initiale if page_initiale in pages else "dashboard")
    ui_log("Prêt. Sélectionne un navigateur puis clique sur Démarrer.")
    root.mainloop()
    return result["cfg"]



def _pids_navigateur_pour_profil(user_data_dir: Path) -> list[int]:
    pids = []
    cible = str(user_data_dir)
    proc_root = Path("/proc")
    if not proc_root.exists():
        return pids
    for proc in proc_root.iterdir():
        if not proc.name.isdigit():
            continue
        try:
            cmd = (proc / "cmdline").read_bytes().decode(errors="ignore")
        except OSError:
            continue
        if "brave" in cmd.lower() and cible in cmd:
            pids.append(int(proc.name))
    return pids


def fermer_navigateur(holder: dict, force_kill: bool = False) -> None:
    ctx = holder.get("ctx")
    try:
        if ctx:
            ctx.close()
    except Exception:
        pass
    holder["ctx"] = None
    if not force_kill:
        return
    user_data_dir = holder.get("user_data_dir")
    if not user_data_dir:
        return
    pids = _pids_navigateur_pour_profil(Path(user_data_dir))
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if pids:
        time.sleep(0.5)
    for pid in _pids_navigateur_pour_profil(Path(user_data_dir)):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass








def ouvrir_session(pw, args, holder: dict):
    """Ouvre une session navigateur séparée (profil dédié app) en réutilisant la connexion Instagram existante."""
    headless = not args.show_window
    navigateur = getattr(args, "navigateur", None) or charger_config().get("navigateur") or "brave"
    navigateur = str(navigateur).lower()
    if navigateur not in NAVIGATEURS_SUPPORTES:
        navigateur = "brave"
    holder["navigateur"] = navigateur

    source_dir = navigateur_user_data_dir_defaut(navigateur)
    profile_directory = getattr(args, "browser_profile_directory", "Default") or "Default"
    if navigateur == "firefox":
        profile_directory = "profile"
    session_dir = SESSION_DIR / navigateur
    holder["user_data_dir"] = str(session_dir)

    if not source_dir.exists():
        demander_connexion_manuelle(navigateur)

    session_dir.mkdir(parents=True, exist_ok=True)
    besoin_sync = not (session_dir / profile_directory).exists()

    if not besoin_sync:
        ctx, page = lancer_navigateur(pw, navigateur, headless, user_data_dir=session_dir, profile_directory=profile_directory)
        holder["ctx"] = ctx
        aller_accueil(page)
        if detecter_verification(page):
            raise VerificationRequise()
        if est_connecte(page):
            log(f"Session active : compte Instagram trouvé ({navigateur}, session app).")
            return page
        try:
            ctx.close()
        except Exception:
            pass
        holder["ctx"] = None
        besoin_sync = True

    log(f"Synchronisation de la session Instagram depuis {navigateur}...")
    _copier_profil_session(source_dir, profile_directory, session_dir, navigateur)
    ctx, page = lancer_navigateur(pw, navigateur, headless, user_data_dir=session_dir, profile_directory=profile_directory)
    holder["ctx"] = ctx
    aller_accueil(page)
    if detecter_verification(page):
        raise VerificationRequise()
    if not est_connecte(page):
        try:
            ctx.close()
        except Exception:
            pass
        holder["ctx"] = None
        demander_connexion_manuelle(navigateur)
    log(f"Session active : compte Instagram trouvé dans {navigateur}.")
    return page


# --------------------------------------------------------------------------- #
# Défilement et likes
# --------------------------------------------------------------------------- #
def defiler_un_peu(page) -> None:
    """Petits incréments de molette (60-140 px), avec micro-pauses ; rarement un léger retour en arrière."""
    page.mouse.move(random.randint(300, 700), random.randint(250, 500))
    total = random.randint(250, 650)
    fait = 0
    while fait < total:
        pas = random.randint(60, 140)
        page.mouse.wheel(0, pas)
        fait += pas
        page.wait_for_timeout(random.randint(30, 140))
    if random.random() < 0.04:  # geste humain occasionnel
        page.mouse.wheel(0, -random.randint(40, 120))


# Marque (dans le DOM, pas en mémoire Python) le premier post non traité traversant la zone centrale.
JS_MARQUER_POST = """
() => {
  const vh = window.innerHeight;
  for (const a of document.querySelectorAll('article:not([data-imh])')) {
    const r = a.getBoundingClientRect();
    if (r.top < vh * 0.65 && r.bottom > vh * 0.35) { a.dataset.imh = 'en-cours'; return true; }
  }
  return false;
}
"""
JS_TERMINER_POST = "() => document.querySelectorAll('[data-imh=en-cours]').forEach(e => e.dataset.imh = 'fait')"


def tenter_like(page, post, libs: dict, dry_run: bool) -> str:
    """
    Retourne 'aime' | 'simule' | 'deja' | 'echec'.
    Bouton introuvable ou état illisible → UNE nouvelle tentative, puis abandon (post suivant).
    """
    # SÉLECTEURS NON VALIDÉS sur l'interface Instagram réelle (basés sur aria-label du svg du cœur).
    sel_like = selecteur_aria(libs["like"])
    sel_unlike = selecteur_icone(libs["unlike"])  # NON VALIDÉ : icône « déjà aimé »
    a_clique = False
    for essai in (1, 2):
        try:
            if post.locator(sel_unlike).count() > 0:
                return "aime" if a_clique else "deja"  # jamais de re-clic sur un post déjà aimé
            bouton = post.locator(sel_like).first
            if bouton.count() > 0:
                if dry_run:
                    log("[DRY-RUN] Like simulé (aucune action effectuée).")
                    return "simule"
                bouton.hover(timeout=3000)
                page.wait_for_timeout(random.randint(200, 700))
                bouton.click(timeout=4000)
                a_clique = True
                post.locator(sel_unlike).first.wait_for(timeout=3000)  # vérifie le changement d'état
                return "aime"
        except (PWTimeout, PWError):
            pass  # bouton illisible / pas de changement d'état → on retente une fois
        if essai == 1:
            time.sleep(random.uniform(1.0, 2.0))
    return "aime" if a_clique and post.locator(sel_unlike).count() > 0 else "echec"


def traiter_posts_visibles(page, libs: dict, taux: float, dry_run: bool, cible: int, only_scroll: bool, only_likes: bool, max_consecutifs: int) -> None:
    for _ in range(2):  # au plus 2 posts par cycle de défilement
        if not only_scroll and ETAT["likes"] >= cible:
            return
        if not page.evaluate(JS_MARQUER_POST):
            return
        post = page.locator('article[data-imh="en-cours"]').first
        try:
            if only_scroll:
                ETAT["likes_consecutifs"] = 0
                ETAT["cooldown_posts"] = 0
                continue

            limite = max(1, max_consecutifs)
            if ETAT.get("cooldown_posts", 0) > 0:
                ETAT["cooldown_posts"] -= 1
                ETAT["likes_consecutifs"] = 0
                page.wait_for_timeout(random.randint(400, 1200))
                continue

            peut_liker = ETAT["likes_consecutifs"] < limite
            doit_liker = False
            if only_likes:
                doit_liker = peut_liker
            else:
                doit_liker = peut_liker and (random.random() < taux)

            if not peut_liker and not only_scroll:
                # Après une série de likes, on laisse passer quelques posts
                ETAT["cooldown_posts"] = random.randint(1, 3)
                ETAT["likes_consecutifs"] = 0
                log("Pause likes : on saute quelques posts pour éviter un pattern.")
                page.wait_for_timeout(random.randint(400, 1200))
                continue

            if doit_liker:
                delai = random.uniform(1.5, 9.5)
                log(f"Post ciblé : pause {delai:.1f}s avant like...")
                page.wait_for_timeout(int(delai * 1000))
                visible = False
                try:
                    visible = post.is_visible() and post.bounding_box() is not None
                except PWError:
                    visible = False
                if not visible:
                    ETAT["likes_consecutifs"] = 0
                    continue
                res = tenter_like(page, post, libs, dry_run)
                if res in ("aime", "simule"):
                    ETAT["likes"] += 1
                    ETAT["likes_consecutifs"] += 1
                    log(f"Like {'simulé' if res == 'simule' else 'effectué'} ({ETAT['likes']}/{cible}).")
                    if ETAT["likes_consecutifs"] >= limite:
                        ETAT["cooldown_posts"] = random.randint(1, 3)
                elif res == "echec":
                    ETAT["likes_consecutifs"] = 0
                elif res == "deja":
                    # déjà aimé : on ne force pas un like, on continue naturellement
                    pass
                page.wait_for_timeout(random.randint(800, 2500))
            else:
                ETAT["likes_consecutifs"] = 0
                page.wait_for_timeout(random.randint(400, 1200))
        finally:
            page.evaluate(JS_TERMINER_POST)


def boucle_principale(page, args, cible: int, duree_max: int) -> str:
    taux = random.uniform(*TAUX_LIKE)
    libs = LIBELLES[detecter_langue(page)]
    only_scroll = bool(getattr(args, "only_scroll", False))
    only_likes = bool(getattr(args, "only_likes", False))
    max_consecutifs = int(getattr(args, "max_consecutive_likes", 2) or 2)
    max_scrolls = int(getattr(args, "max_scrolls", 0) or 0)
    mode = "scroll seulement" if only_scroll else ("likes seulement" if only_likes else "scroll + likes")
    cible_txt = "∞" if only_scroll else str(cible)
    scroll_txt = str(max_scrolls) if max_scrolls > 0 else "∞"
    log(f"Objectif : {cible_txt} likes max, {scroll_txt} scrolls max, {duree_max // 60} min max, taux de like ≈ {taux:.0%}, max likes consécutifs={max_consecutifs}, mode={mode}"
        f"{' [DRY-RUN]' if args.dry_run else ''}.")
    dernier_reload = time.monotonic()
    while True:
        if BOT_STOP.get("stop"):
            return "arret_demande"
        if temps_ecoule() >= duree_max:
            return "duree_max_atteinte"
        if not only_scroll and ETAT["likes"] >= cible:
            return "objectif_likes_atteint"
        if max_scrolls > 0 and ETAT["scrolls"] >= max_scrolls:
            return "objectif_scrolls_atteint"
        verifier_etat_page(page)
        gerer_popups(page)
        defiler_un_peu(page)
        ETAT["scrolls"] += 1
        log_progression()
        traiter_posts_visibles(page, libs, taux, args.dry_run, cible, only_scroll, only_likes, max_consecutifs)
        if max_scrolls > 0 and ETAT["scrolls"] >= max_scrolls:
            return "objectif_scrolls_atteint"
        time.sleep(random.uniform(*PAUSE_LECTURE))  # « lecture »
        if time.monotonic() - dernier_reload >= RELOAD_TOUTES_S:
            log("Rechargement périodique (libère la mémoire du DOM).")
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(random.randint(2000, 3500))
            dernier_reload = time.monotonic()
            verifier_etat_page(page)
            libs = LIBELLES[detecter_langue(page)]


BOT_STOP = {"stop": False, "holder": None}

def demander_arret_bot():
    BOT_STOP["stop"] = True
    h = BOT_STOP.get("holder")
    if h:
        try:
            fermer_navigateur(h, force_kill=True)
        except Exception:
            pass

def lancer_bot(args) -> int:
    BOT_STOP["stop"] = False
    # SIGTERM traité comme Ctrl+C → fermeture propre du navigateur (main thread only)
    try:
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    except Exception:
        pass

    cfg = charger_config()
    if getattr(args, "navigateur", None) is None:
        args.navigateur = cfg.get("navigateur", "brave")
    if args.max_likes is None:
        args.max_likes = int(cfg.get("max_likes", 0) or 0)
    if args.max_scrolls is None:
        args.max_scrolls = int(cfg.get("max_scrolls", 0) or 0)
    if args.duration_min is None:
        args.duration_min = int(cfg.get("duree_minutes", 0) or 0)
    if args.max_consecutive_likes is None:
        args.max_consecutive_likes = int(cfg.get("max_consecutive_likes", 2) or 2)
    if not args.only_scroll and not args.only_likes:
        if cfg.get("only_scroll"):
            args.only_scroll = True
        elif cfg.get("only_likes"):
            args.only_likes = True
    if not getattr(args, "show_window", False) and cfg.get("show_window", False):
        args.show_window = True
    if getattr(args, "browser_profile_directory", None) in (None, "", "Default") and cfg.get("browser_profile_directory"):
        args.browser_profile_directory = cfg.get("browser_profile_directory")

    stats = charger_stats()
    only_scroll = bool(getattr(args, "only_scroll", False))
    only_likes = bool(getattr(args, "only_likes", False))
    max_likes = int(getattr(args, "max_likes", 0) or 0)
    max_scrolls = int(getattr(args, "max_scrolls", 0) or 0)
    max_consecutifs = int(getattr(args, "max_consecutive_likes", 2) or 2)
    duration_min = int(getattr(args, "duration_min", 0) or 0)
    daily_like_limit = normaliser_limite_quotidienne(cfg.get("daily_like_limit", PLAFOND_QUOTIDIEN))
    daily_scroll_limit = normaliser_limite_quotidienne(cfg.get("daily_scroll_limit", None))
    restant_likes = None if daily_like_limit is None else (daily_like_limit - likes_du_jour(stats))
    restant_scrolls = None if daily_scroll_limit is None else (daily_scroll_limit - scrolls_du_jour(stats))
    if max_consecutifs < 1:
        max_consecutifs = 1
    if not only_scroll and restant_likes is not None and restant_likes <= 0 and not getattr(args,'dry_run',False):
        log(f"Plafond quotidien likes atteint ({daily_like_limit}) : aucune action aujourd'hui.")
        return 0
    if not only_likes and restant_scrolls is not None and restant_scrolls <= 0:
        log(f"Plafond quotidien scrolls atteint ({daily_scroll_limit}) : aucune action aujourd'hui.")
        return 0

    if max_likes > 0:
        cible = max_likes
    else:
        cible = random.randint(*CIBLE_LIKES)
    if not getattr(args,'dry_run',False) and not only_scroll and restant_likes is not None:
        cible = min(cible, max(0, restant_likes))
    if only_scroll:
        cible = 0

    cible_scrolls = None
    if max_scrolls > 0:
        cible_scrolls = max_scrolls
    if restant_scrolls is not None:
        cible_scrolls = restant_scrolls if cible_scrolls is None else min(cible_scrolls, max(0, restant_scrolls))
    args.max_consecutive_likes = max_consecutifs
    args.max_scrolls = cible_scrolls if cible_scrolls is not None else 0
    if duration_min > 0:
        duree_max = duration_min * 60
    else:
        duree_max = random.randint(DUREE_MAX_MIN[0] * 60, DUREE_MAX_MIN[1] * 60)

    ETAT["debut"] = time.monotonic()
    motif, code = "inconnu", 0
    holder = {"ctx": None, "user_data_dir": str(SESSION_DIR / str(getattr(args,'navigateur','brave'))), "navigateur": getattr(args,'navigateur','brave')}
    BOT_STOP["holder"] = holder
    _load_playwright()
    try:
        with sync_playwright() as pw:
            try:
                page = ouvrir_session(pw, args, holder)
                motif = boucle_principale(page, args, cible, duree_max)
            except VerificationRequise:
                motif, code = "verification_securite", 2
                print("\n" + "!" * 60 + "\n VÉRIFICATION DE SÉCURITÉ INSTAGRAM DÉTECTÉE.\n Session arrêtée immédiatement ; aucun contournement n'est tenté.\n" + "!" * 60, flush=True)
            except SessionExpiree:
                motif, code = "session_expiree", 3
                log(f"Session Instagram non connectée dans {holder.get('navigateur','navigateur')}. Connecte-toi dans le navigateur puis relance.")
            except KeyboardInterrupt:
                motif = "interruption_utilisateur"
                log("Interruption (Ctrl+C) : fermeture de l'application et du navigateur…")
                fermer_navigateur(holder, force_kill=True)
            except PWError as e:
                motif, code = "erreur_playwright", 1
                log(f"Erreur Playwright : {str(e).splitlines()[0]}")
            finally:
                if motif == "interruption_utilisateur":
                    fermer_navigateur(holder, force_kill=True)
                else:
                    fermer_navigateur(holder, force_kill=False)
    except KeyboardInterrupt:
        motif = "interruption_utilisateur"
        fermer_navigateur(holder, force_kill=True)
    except EOFError:
        motif = "interruption_utilisateur"
        fermer_navigateur(holder, force_kill=True)
    except SystemExit as e:
        motif = "arret"
        code = e.code if isinstance(e.code, int) else 1
        if e.code:
            log(str(e))
        fermer_navigateur(holder, force_kill=False)
    finally:
        ETAT["fin"] = time.monotonic()
        ETAT["fini"] = True
        try:
            sauver_stats(stats, motif, getattr(args, 'dry_run', False))
        except Exception:
            pass
        BOT_STOP["holder"] = None
        log(f"Terminé ({motif}) | Likes : {ETAT['likes']} | Scrolls : {ETAT['scrolls']} | Durée : {fmt_duree(temps_ecoule())}")
    return code


# --------------------------------------------------------------------------- #
# Programme principal
# --------------------------------------------------------------------------- #
def main() -> int:
    p = argparse.ArgumentParser(
        description="IMHuman — dashboard et automatisation Instagram (session navigateur locale).",
        epilog=(
            "Sans argument: ouvre le dashboard.\n"
            "Exemples:\n"
            "  ./lancer.sh                          ouvre le dashboard\n"
            "  ./lancer.sh --config                 ouvre dashboard (page config)\n"
            "  ./lancer.sh --run --browser chrome   lance directement\n"
            "  ./lancer.sh --run --only-scroll --show-window\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--run", action="store_true", help="lance directement le bot (sans dashboard)")
    p.add_argument("--dashboard", action="store_true", help="ouvre le dashboard")
    p.add_argument("--config", action="store_true", help="ouvre le dashboard sur la page configuration")
    p.add_argument("--show-window", action="store_true", help="affiche la fenêtre du navigateur")
    p.add_argument("--panel", action="store_true", help="compat: ancien mini panneau")
    p.add_argument("--browser", "--navigateur", dest="navigateur", default=None, choices=list(NAVIGATEURS_SUPPORTES), help="navigateur à utiliser")
    p.add_argument("--browser-profile-directory", "--brave-profile-directory", dest="browser_profile_directory", default=None, help="nom du profil navigateur source (Default...) ")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--only-scroll", action="store_true", help="fait uniquement défiler le fil (aucun like)")
    mode.add_argument("--only-likes", action="store_true", help="like les posts rencontrés")
    p.add_argument("--dry-run", action="store_true", help="simule les likes sans action réelle")
    p.add_argument("--max-likes", type=int, default=None, help="max likes / session (défaut: config)")
    p.add_argument("--max-scrolls", type=int, default=None, help="max scrolls / session (défaut: config)")
    p.add_argument("--duration-min", type=int, default=None, help="durée en minutes (défaut: config)")
    p.add_argument("--max-consecutive-likes", type=int, default=None, help="max likes consécutifs")
    args = p.parse_args()

    if args.config and not args.run:
        ouvrir_dashboard(page_initiale="config")
        return 0
    if args.dashboard or (not args.run and not args.config and len(sys.argv) == 1):
        ouvrir_dashboard(page_initiale="dashboard")
        return 0

    if args.panel:
        lancer_panel()
    return lancer_bot(args)


if __name__ == "__main__":
    sys.exit(main())
