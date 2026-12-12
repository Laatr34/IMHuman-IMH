#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IMHuman — prototype de navigation « humaine » sur le fil Instagram d'un compte réel.

- Défile le fil d'accueil (/) par petits incréments irréguliers, avec des pauses de 3 à 10 s.
- Aime aléatoirement ~20-30 % des publications rencontrées (jamais toutes).
- Ne commente pas, ne publie pas, ne s'abonne pas (aucun code de ce type dans ce fichier).
- S'arrête proprement : durée aléatoire 15-25 min, 15-20 likes, plafond quotidien,
  vérification de sécurité Instagram (arrêt immédiat), Ctrl+C.
- Objectif prioritaire : RAM < 500 Mo (options Brave sobres, rechargement périodique,
  aucun historique de posts en mémoire, panneau Tkinter minimal).

Utilise le compte Instagram déjà connecté dans Brave sur la machine.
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

# Brave est utilisé comme navigateur (installé sur le système).

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

# --------------------------------------------------------------------------- #
# Constantes modifiables
# --------------------------------------------------------------------------- #
BASE_URL = "https://www.instagram.com"
PROFIL_DIR = Path("./instagram_profile")      # session persistante dédiée (cookies)
STATS_FILE = Path("./stats_instagram.json")   # historique + compteur quotidien
CONFIG_FILE = Path("./config_instagram.json")  # configuration utilisateur

# Plafond quotidien GLOBAL de likes (modifiable).
# Justification : un utilisateur réel aime typiquement quelques dizaines de posts par jour ;
# 40 = environ 2 sessions de 15-20 likes. C'est assez bas pour rester discret et limiter le
# risque de blocage d'action du compte, tout en laissant une activité utile.
PLAFOND_QUOTIDIEN = 40

TAUX_LIKE = (0.20, 0.30)          # fraction de posts aimés (tirée une fois par session)
DUREE_MAX_MIN = (15, 25)          # arrêt automatique après X minutes (aléatoire)
CIBLE_LIKES = (15, 20)            # arrêt dès N likes (aléatoire, fixé au démarrage)
PAUSE_LECTURE = (3.0, 10.0)       # secondes entre deux défilements
RELOAD_TOUTES_S = 10 * 60         # page.reload() toutes les 10 min pour vider le DOM
VIEWPORT = {"width": 1024, "height": 768}
BLOQUER_MEDIAS = True             # n'autorise pas le chargement des vidéos/audio (économie de RAM)

# Arguments Brave orientés faible consommation mémoire / camouflage
ARGS_BRAVE = [
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--mute-audio",
    "--disable-extensions",
    "--disable-blink-features=AutomationControlled",  # masque navigator.webdriver
    "--disable-software-rasterizer",
    "--js-flags=--max-old-space-size=256",            # plafonne le tas JS V8
    "--disk-cache-size=67108864",                     # 64 Mo : évite de re-télécharger sur connexions lentes
    "--disable-quic",                                 # plus stable sur connexions à latence élevée
    "--no-first-run",
    "--no-default-browser-check",
]
if hasattr(os, "geteuid") and os.geteuid() == 0:
    ARGS_BRAVE.append("--no-sandbox")              # nécessaire si lancé en root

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
        tk.Label(titles, text="Session Instagram (Brave)", bg="#1f1f24", fg="#b8b8c2", font=("TkDefaultFont", 9)).pack(anchor="w")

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


def trouver_brave() -> str:
    """Retourne le chemin de l'exécutable Brave."""
    for nom in ("brave-browser", "brave", "brave-browser-stable"):
        chemin = shutil.which(nom)
        if chemin:
            return chemin
    for chemin in ("/usr/bin/brave-browser", "/usr/bin/brave", "/snap/bin/brave", "/opt/brave.com/brave/brave-browser"):
        if os.path.isfile(chemin) and os.access(chemin, os.X_OK):
            return chemin
    raise SystemExit("Brave introuvable. Installez Brave (ex: brave-browser) puis relancez.")


def brave_user_data_dir_defaut() -> Path:
    for p in (
        Path.home() / ".config/BraveSoftware/Brave-Browser",
        Path.home() / ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",
        Path.home() / "snap/brave/current/.config/BraveSoftware/Brave-Browser",
    ):
        if p.exists():
            return p
    return Path.home() / ".config/BraveSoftware/Brave-Browser"


def lancer_brave(pw, headless: bool, user_data_dir: Path = PROFIL_DIR, profile_directory: str | None = None):
    """Ouvre Brave avec un profil persistant."""
    executable = trouver_brave()
    args = list(ARGS_BRAVE)
    if profile_directory:
        args.append(f"--profile-directory={profile_directory}")
    try:
        ctx = pw.chromium.launch_persistent_context(
            str(user_data_dir),
            executable_path=executable,
            headless=headless,
            viewport=VIEWPORT,
            args=args,
            ignore_default_args=["--enable-automation"],
            service_workers="block",
        )
    except PWError as e:
        msg = str(e)
        if "ProcessSingleton" in msg or "profile is already in use" in msg.lower() or "existing browser" in msg.lower():
            raise SystemExit(
                f"Impossible d'utiliser ce profil Brave ({user_data_dir}) : il est déjà ouvert.\n"
                "→ Fermez complètement Brave puis relancez, ou utilisez le profil dédié (sans --use-brave-profile)."
            )
        raise SystemExit(f"Impossible de lancer Brave ({executable}) : {e}")
    ctx.set_default_navigation_timeout(60000)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    appliquer_stealth(ctx, page)
    if BLOQUER_MEDIAS:
        def _filtrer_requete(route):
            req = route.request
            if req.resource_type in ("media", "font"):
                return route.abort()
            if req.resource_type == "image":
                # Autorise les images Instagram nécessaires, bloque le reste (économie bande passante)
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


def demander_connexion_manuelle() -> None:
    """Demande à l'utilisateur de connecter Instagram dans Brave (sans ouvrir de navigateur)."""
    raise SystemExit(
        "Aucun compte Instagram connecté trouvé.\n"
        "→ Ouvrez Brave manuellement, connectez-vous à votre compte Instagram, puis relancez l'application."
    )


def _processus_brave_actif(user_data_dir: Path) -> bool:
    if _pids_brave_pour_profil(user_data_dir):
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
    if _processus_brave_actif(user_data_dir):
        return
    for nom in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
        p = user_data_dir / nom
        try:
            if p.is_symlink() or p.exists():
                p.unlink()
                log(f"Verrou Brave obsolète supprimé: {p.name}")
        except OSError:
            pass


def _brave_profile_verrouille(user_data_dir: Path) -> bool:
    if _processus_brave_actif(user_data_dir):
        return True
    # Fichiers singleton présents mais aucun process Brave: obsolètes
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
        "max_likes": 0,          # 0 = auto
        "max_scrolls": 0,        # 0 = auto (pas de limite session)
        "duree_minutes": 0,      # 0 = auto
        "max_consecutive_likes": 2,
        "only_scroll": False,
        "only_likes": False,
        "daily_like_limit": 40,  # None/undefined = infini
        "daily_scroll_limit": None, # None/undefined = infini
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
    # daily_scroll_limit: absent/undefined/"",None => None ; 0 ou nombre => valeur numérique
    dsl = cfg.get("daily_scroll_limit", None)
    if dsl is None or (isinstance(dsl, str) and dsl.strip().lower() in {"undefined", "infini", "infinite", "none", "null", "illimite", "illimité", ""}):
        cfg["daily_scroll_limit"] = None
    else:
        try:
            cfg["daily_scroll_limit"] = max(0, int(dsl))
        except (TypeError, ValueError):
            cfg["daily_scroll_limit"] = None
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
    cfg = charger_config()
    try:
        import tkinter as tk
        from tkinter import ttk, messagebox
    except Exception as e:
        raise SystemExit(f"Tkinter indisponible pour --config : {e}")

    result = {"cfg": None}
    root = tk.Tk()
    root.title("IMHuman - Configuration")
    root.geometry("500x470")
    root.resizable(False, False)
    root.configure(bg="#1f1f24")

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure("TFrame", background="#1f1f24")
    style.configure("Card.TFrame", background="#2a2a31")
    style.configure("TLabel", background="#2a2a31", foreground="#f2f2f2", font=("TkDefaultFont", 10))
    style.configure("Header.TLabel", background="#1f1f24", foreground="#ffffff", font=("TkDefaultFont", 14, "bold"))
    style.configure("Sub.TLabel", background="#1f1f24", foreground="#b8b8c2", font=("TkDefaultFont", 9))
    style.configure("TEntry", fieldbackground="#1b1b20", foreground="#ffffff")
    style.configure("TCombobox", fieldbackground="#1b1b20", foreground="#ffffff")
    style.configure("Accent.TButton", font=("TkDefaultFont", 10, "bold"))

    header = ttk.Frame(root, padding=(16, 14, 16, 8))
    header.pack(fill="x")
    logo = _dessiner_logo_imh(header, tk, size=58, bg="#1f1f24")
    logo.pack(side="left", padx=(0, 12))
    title_box = ttk.Frame(header)
    title_box.pack(side="left", fill="x")
    ttk.Label(title_box, text="IMHuman", style="Header.TLabel").pack(anchor="w")
    ttk.Label(title_box, text="Configuration de session Instagram", style="Sub.TLabel").pack(anchor="w")

    card = ttk.Frame(root, padding=16, style="Card.TFrame")
    card.pack(fill="both", expand=True, padx=16, pady=(0, 16))

    v_likes = tk.StringVar(value=str(cfg.get("max_likes", 0)))
    v_scrolls = tk.StringVar(value=str(cfg.get("max_scrolls", 0)))
    v_duree = tk.StringVar(value=str(cfg.get("duree_minutes", 0)))
    v_cons = tk.StringVar(value=str(cfg.get("max_consecutive_likes", 2)))
    v_daily_likes = tk.StringVar(value=("undefined" if cfg.get("daily_like_limit") is None else str(cfg.get("daily_like_limit", 40))))
    v_daily_scrolls = tk.StringVar(value=("undefined" if cfg.get("daily_scroll_limit") is None else str(cfg.get("daily_scroll_limit", 0))))
    v_mode = tk.StringVar(value="scroll" if cfg.get("only_scroll") else ("likes" if cfg.get("only_likes") else "mix"))

    champs = [
        ("Max likes / session (0 = auto)", v_likes),
        ("Max scrolls / session (0 = auto)", v_scrolls),
        ("Durée (minutes, 0 = auto)", v_duree),
        ("Likes consécutifs max", v_cons),
        ("Limite likes / jour (undefined = infini)", v_daily_likes),
        ("Limite scrolls / jour (undefined = infini)", v_daily_scrolls),
    ]
    for i, (label, var) in enumerate(champs):
        ttk.Label(card, text=label).grid(row=i, column=0, sticky="w", pady=7)
        e = ttk.Entry(card, textvariable=var, width=14)
        e.grid(row=i, column=1, sticky="e", pady=7)
    ttk.Label(card, text="Mode").grid(row=6, column=0, sticky="w", pady=7)
    ttk.Combobox(card, textvariable=v_mode, values=["mix", "scroll", "likes"], width=12, state="readonly").grid(row=6, column=1, sticky="e", pady=7)
    card.columnconfigure(0, weight=1)

    def _parse_limit(raw: str, allow_undefined_infini: bool = True):
        t = raw.strip()
        if allow_undefined_infini and t.lower() in {"undefined", "infini", "infinite", "none", "null", "illimite", "illimité", ""}:
            return None
        n = int(t)
        if n < 0:
            return None
        return n

    def save():
        try:
            ml = max(0, int(v_likes.get().strip() or 0))
            ms = max(0, int(v_scrolls.get().strip() or 0))
            dm = max(0, int(v_duree.get().strip() or 0))
            mc = max(1, int(v_cons.get().strip() or 2))
            daily_likes = _parse_limit(v_daily_likes.get())
            daily_scrolls = _parse_limit(v_daily_scrolls.get())
        except ValueError:
            messagebox.showerror("Erreur", "Valeurs numériques invalides (ou utilisez undefined).")
            return
        mode = v_mode.get()
        out = {
            "max_likes": ml,
            "max_scrolls": ms,
            "duree_minutes": dm,
            "max_consecutive_likes": mc,
            "daily_like_limit": daily_likes,
            "daily_scroll_limit": daily_scrolls,
            "only_scroll": mode == "scroll",
            "only_likes": mode == "likes",
        }
        sauver_config(out)
        result["cfg"] = out
        root.destroy()

    def cancel():
        root.destroy()

    btns = ttk.Frame(root)
    btns.pack(fill="x", padx=16, pady=(0, 16))
    ttk.Button(btns, text="Enregistrer", command=save, style="Accent.TButton").pack(side="right", padx=4)
    ttk.Button(btns, text="Annuler", command=cancel).pack(side="right")
    root.mainloop()
    return result["cfg"]


def _pids_brave_pour_profil(user_data_dir: Path) -> list[int]:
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


def fermer_brave(holder: dict, force_kill: bool = False) -> None:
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
    pids = _pids_brave_pour_profil(Path(user_data_dir))
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if pids:
        time.sleep(0.5)
    for pid in _pids_brave_pour_profil(Path(user_data_dir)):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


SESSION_DIR = Path("./brave_session_profile")  # profil Brave dédié à l'app (session séparée)


def _copier_profil_brave_session(src_user_data: Path, profile_directory: str, dst_user_data: Path) -> None:
    """Copie minimale du profil Brave pour réutiliser la connexion Instagram sans fermer Brave."""
    src = src_user_data / profile_directory
    dst = dst_user_data / profile_directory
    if not src.exists():
        return
    dst.mkdir(parents=True, exist_ok=True)
    # Fichiers utiles pour la session/cookies
    noms = {
        "Cookies", "Cookies-journal", "Login Data", "Login Data-journal",
        "Web Data", "Web Data-journal", "Preferences", "Secure Preferences",
        "Network Persistent State", "Extension Cookies", "Extension Cookies-journal",
    }
    for nom in noms:
        s = src / nom
        if s.is_file():
            try:
                shutil.copy2(s, dst / nom)
            except OSError:
                pass
    # Dossiers utiles
    for nom in ("Network", "Local Storage", "Session Storage", "IndexedDB", "Service Worker", "Storage"):
        s = src / nom
        d = dst / nom
        if s.is_dir():
            try:
                shutil.copytree(s, d, dirs_exist_ok=True)
            except OSError:
                pass
    # "Local State" au niveau user-data
    ls = src_user_data / "Local State"
    if ls.is_file():
        try:
            shutil.copy2(ls, dst_user_data / "Local State")
        except OSError:
            pass


def ouvrir_session(pw, args, holder: dict):
    """Ouvre une session Brave séparée (profil dédié app) en réutilisant la connexion Instagram du Brave existant."""
    headless = not args.show_window
    brave_dir = brave_user_data_dir_defaut()
    brave_profile_dir = getattr(args, "brave_profile_directory", "Default") or "Default"
    session_dir = SESSION_DIR
    holder["user_data_dir"] = str(session_dir)

    if not brave_dir.exists():
        demander_connexion_manuelle()

    # Utilise une session dédiée à l'app pour ne pas dépendre du Brave déjà ouvert.
    session_dir.mkdir(parents=True, exist_ok=True)
    # Copier cookies/session depuis Brave existant si notre session n'est pas encore connectée
    besoin_sync = not (session_dir / brave_profile_dir).exists()

    # On tente d'abord la session app existante
    if not besoin_sync:
        ctx, page = lancer_brave(pw, headless, user_data_dir=session_dir, profile_directory=brave_profile_dir)
        holder["ctx"] = ctx
        aller_accueil(page)
        if detecter_verification(page):
            raise VerificationRequise()
        if est_connecte(page):
            log("Session active : compte Instagram trouvé (session Brave app).")
            return page
        try:
            ctx.close()
        except Exception:
            pass
        holder["ctx"] = None
        besoin_sync = True

    # Synchronise depuis le profil Brave principal (même s'il est ouvert) puis ouvre une autre session Brave
    log("Synchronisation de la session Instagram depuis le profil Brave...")
    _copier_profil_brave_session(brave_dir, brave_profile_dir, session_dir)
    ctx, page = lancer_brave(pw, headless, user_data_dir=session_dir, profile_directory=brave_profile_dir)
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
        demander_connexion_manuelle()
    log("Session active : compte Instagram trouvé dans Brave.")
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


# --------------------------------------------------------------------------- #
# Programme principal
# --------------------------------------------------------------------------- #
def main() -> int:
    p = argparse.ArgumentParser(
        description="IMHuman — navigation automatique du fil Instagram avec le compte déjà connecté dans Brave.",
        epilog=(
            "Processus:\n"
            "  1. Connectez-vous à Instagram dans Brave (manuellement).\n"
            "  2. Lancez: ./lancer.sh (l'app ouvre sa propre session Brave).\n"
            "\n"
            "Exemples:\n"
            "  ./lancer.sh --config                régler likes/scrolls/limites\n"
            "  ./lancer.sh                         scroll + likes (défaut)\n"
            "  ./lancer.sh --only-scroll           scroll seulement\n"
            "  ./lancer.sh --only-likes --max-likes 10\n"
            "  ./lancer.sh --dry-run --show-window test visible sans liker réellement\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--show-window", action="store_true", help="affiche la fenêtre Brave (headless=False)")
    p.add_argument("--panel", action="store_true", help="petit tableau de bord Tkinter")
    p.add_argument("--brave-profile-directory", default="Default",
                   help="nom du profil Brave à utiliser (défaut: Default)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--only-scroll", action="store_true", help="fait uniquement défiler le fil (aucun like)")
    mode.add_argument("--only-likes", action="store_true", help="like les posts rencontrés (sans mode aléatoire)")
    p.add_argument("--dry-run", action="store_true", help="simule les likes sans les effectuer (test sans action réelle)")
    p.add_argument("--max-likes", type=int, default=None,
                   help="nombre max de likes pour cette session (défaut: config ou aléatoire sûr)")
    p.add_argument("--max-scrolls", type=int, default=None,
                   help="nombre max de scrolls pour cette session (défaut: config ou illimité)")
    p.add_argument("--duration-min", type=int, default=None,
                   help="durée de fonctionnement en minutes (défaut: config ou aléatoire 15-25)")
    p.add_argument("--max-consecutive-likes", type=int, default=None,
                   help="max de likes d'affilée avant de scroller sans liker (défaut: config ou 2)")
    p.add_argument("--config", action="store_true", help="ouvre une petite fenêtre pour régler la configuration")
    args = p.parse_args()

    if args.config:
        cfg = ouvrir_config_gui()
        if cfg:
            log(f"Configuration enregistrée dans {CONFIG_FILE}")
        return 0

    cfg = charger_config()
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

    # SIGTERM traité comme Ctrl+C → fermeture propre du navigateur
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))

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
    if not only_scroll and restant_likes is not None and restant_likes <= 0 and not args.dry_run:
        log(f"Plafond quotidien likes atteint ({daily_like_limit}) : aucune action aujourd'hui.")
        return 0
    if not only_likes and restant_scrolls is not None and restant_scrolls <= 0:
        log(f"Plafond quotidien scrolls atteint ({daily_scroll_limit}) : aucune action aujourd'hui.")
        return 0

    if max_likes > 0:
        cible = max_likes
    else:
        cible = random.randint(*CIBLE_LIKES)
    if not args.dry_run and not only_scroll and restant_likes is not None:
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

    if args.panel:
        lancer_panel()

    ETAT["debut"] = time.monotonic()
    motif, code = "inconnu", 0
    holder = {"ctx": None, "user_data_dir": str(brave_user_data_dir_defaut())}
    try:
        with sync_playwright() as pw:
            try:
                page = ouvrir_session(pw, args, holder)
                motif = boucle_principale(page, args, cible, duree_max)
            except VerificationRequise:
                motif, code = "verification_securite", 2
                print("\n" + "!" * 60 + "\n VÉRIFICATION DE SÉCURITÉ INSTAGRAM DÉTECTÉE.\n"
                      " Une validation MANUELLE est requise (depuis un téléphone ou un autre appareil).\n"
                      " Session arrêtée immédiatement ; aucun contournement n'est tenté.\n" + "!" * 60, flush=True)
            except SessionExpiree:
                motif, code = "session_expiree", 3
                log("Session Instagram non connectée dans Brave.")
            except KeyboardInterrupt:
                motif = "interruption_utilisateur"
                log("Interruption (Ctrl+C) : fermeture de l'application et de Brave…")
                fermer_brave(holder, force_kill=True)
            except PWError as e:
                motif, code = "erreur_playwright", 1
                log(f"Erreur Playwright : {str(e).splitlines()[0]}")
            finally:
                if motif == "interruption_utilisateur":
                    fermer_brave(holder, force_kill=True)
                else:
                    fermer_brave(holder, force_kill=False)
    except KeyboardInterrupt:
        motif = "interruption_utilisateur"
        fermer_brave(holder, force_kill=True)
    except EOFError:
        motif = "interruption_utilisateur"
        fermer_brave(holder, force_kill=True)
    except SystemExit as e:
        motif = "arret"
        code = e.code if isinstance(e.code, int) else 1
        if e.code:
            log(str(e))
        fermer_brave(holder, force_kill=False)
    finally:
        ETAT["fin"] = time.monotonic()
        ETAT["fini"] = True
        try:
            sauver_stats(stats, motif, args.dry_run)
        except Exception:
            pass
        log(f"Terminé ({motif}) | Likes : {ETAT['likes']} | Scrolls : {ETAT['scrolls']} | "
            f"Durée : {fmt_duree(temps_ecoule())}")
    return code


if __name__ == "__main__":
    sys.exit(main())
