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

Utilise un compte Instagram réel connecté dans un profil Brave dédié (./instagram_profile).
"""

import argparse
import json
import os
import random
import re
import shutil
import signal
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
ETAT = {"likes": 0, "scrolls": 0, "debut": time.monotonic(), "fin": None, "fini": False}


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
    q = stats["quotidien"]
    return q["likes"] if q.get("date") == date.today().isoformat() else 0


def sauver_stats(stats: dict, motif: str, dry_run: bool) -> None:
    """Ajoute la session à l'historique (sans l'écraser) et met à jour le plafond quotidien."""
    today = date.today().isoformat()
    if not dry_run:
        stats["quotidien"] = {"date": today, "likes": likes_du_jour(stats) + ETAT["likes"]}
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
    """Fenêtre minimale (3 libellés) dans un thread dédié ; tout appel Tk reste dans ce thread."""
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
        root.title("IMHuman")
        root.geometry("250x110")
        root.resizable(False, False)
        txt = tk.StringVar()
        tk.Label(root, textvariable=txt, justify="left", font=("TkDefaultFont", 11)).pack(padx=12, pady=12)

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


def remplir_login(page, identifiant: str, mot_de_passe: str) -> bool:
    """Tente de remplir le formulaire de login Instagram. Retourne True si soumis."""
    candidats_user = ['input[name="username"]', 'input[name="email"]', 'input[autocomplete="username"]', 'input[aria-label*="Mobile number"]', 'input[aria-label*="username"]']
    candidats_pass = ['input[name="password"]', 'input[name="pass"]', 'input[type="password"]']
    user = passw = None
    for sel in candidats_user:
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            user = loc
            break
    for sel in candidats_pass:
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            passw = loc
            break
    if not user or not passw:
        return False
    user.click()
    user.fill("")
    user.type(identifiant, delay=random.randint(30, 90))
    page.wait_for_timeout(random.randint(400, 900))
    passw.click()
    passw.fill("")
    passw.type(mot_de_passe, delay=random.randint(30, 90))
    page.wait_for_timeout(random.randint(500, 1200))
    # bouton login
    for sel in ('button[type="submit"]', 'div[role="button"]:has-text("Log in")', 'button:has-text("Log in")', 'button:has-text("Se connecter")'):
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            try:
                loc.click(timeout=5000)
                return True
            except PWError:
                pass
    try:
        passw.press("Enter")
        return True
    except PWError:
        return False


def connexion_manuelle(pw, identifiant: str = "", mot_de_passe: str = "") -> None:
    """Ouvre Brave visible, demande une connexion, attend la validation, ferme proprement."""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise SystemExit("Connexion manuelle impossible : aucun affichage graphique détecté (SSH/serveur).\n"
                         "→ Connectez-vous une fois sur une machine avec écran, puis copiez ./instagram_profile ici.")
    ctx, page = lancer_brave(pw, headless=False)
    try:
        page.goto(BASE_URL + "/accounts/login/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3000)
        gerer_popups(page)
        if identifiant and mot_de_passe:
            log("Tentative de connexion automatique au compte Instagram...")
            if remplir_login(page, identifiant, mot_de_passe):
                page.wait_for_timeout(8000)
                gerer_popups(page)
                # gérer dialogs "save login / not now"
                for _ in range(4):
                    gerer_popups(page)
                    try:
                        for txt in ["Save info", "Enregistrer les informations", "Not now", "Pas maintenant"]:
                            b = page.get_by_role("button", name=txt, exact=False)
                            if b.count() > 0 and b.first.is_visible():
                                b.first.click(timeout=1500)
                                page.wait_for_timeout(1200)
                    except PWError:
                        pass
                page.goto(BASE_URL + "/", wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(4000)
                gerer_popups(page)
                if est_connecte(page):
                    log("Connexion validée : compte Instagram connecté.")
                    return
                if detecter_verification(page):
                    raise VerificationRequise()
        for _ in range(3):
            print("\n" + "=" * 60 + "\n CONNEXION MANUELLE REQUISE\n"
                  " Connectez-vous à votre compte Instagram dans l'onglet Brave qui vient de s'ouvrir.\n"
                  " Une fois sur le fil d'actualité, revenez ici et appuyez sur Entrée.\n" + "=" * 60, flush=True)
            try:
                input()
            except EOFError:
                raise SystemExit("Entrée standard indisponible : lancez le programme depuis un terminal.")
            page.goto(BASE_URL + "/", wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_selector('article, a[href*="/direct/inbox"]', timeout=15000)
            except PWTimeout:
                pass
            page.wait_for_timeout(3000)
            gerer_popups(page)
            if est_connecte(page):
                log("Connexion validée : compte Instagram connecté.")
                return
            print("Connexion non détectée. Vérifiez que vous êtes bien connecté au fil, puis réessayez.", flush=True)
        raise SystemExit("Connexion non validée après 3 tentatives.")
    finally:
        try:
            ctx.close()  # fermeture propre : cookies écrits sur disque
        except PWError:
            pass


def _brave_profile_verrouille(user_data_dir: Path) -> bool:
    for nom in ("SingletonLock", "SingletonSocket", "lockfile"):
        p = user_data_dir / nom
        if p.exists():
            return True
    return False


def ouvrir_session(pw, args, holder: dict):
    """Vérifie la session ; privilégie le profil Brave existant si déjà connecté."""
    headless = not args.show_window
    use_brave = bool(getattr(args, "use_brave_profile", False))
    identifiant = getattr(args, "username", "") or os.environ.get("IMH_USERNAME", "")
    mot_de_passe = getattr(args, "password", "") or os.environ.get("IMH_PASSWORD", "")

    brave_dir = brave_user_data_dir_defaut()
    brave_profile_dir = getattr(args, "brave_profile_directory", "Default") or "Default"

    if use_brave:
        log(f"Utilisation du profil Brave existant : {brave_dir} ({brave_profile_dir})")
        ctx, page = lancer_brave(pw, headless, user_data_dir=brave_dir, profile_directory=brave_profile_dir)
        holder["ctx"] = ctx
        aller_accueil(page)
        if detecter_verification(page):
            raise VerificationRequise()
        if not est_connecte(page):
            ctx.close()
            holder["ctx"] = None
            raise SystemExit(
                "Aucun compte Instagram connecté dans ce profil Brave.\n"
                "→ Connectez-vous à Instagram dans Brave, fermez Brave, puis relancez ;\n"
                "  ou utilisez --connexion pour créer une session dans le profil dédié."
            )
        log("Session active : compte Instagram détecté dans Brave.")
        return page

    if args.connexion:
        log("--connexion : suppression du profil dédié existant.")
        shutil.rmtree(PROFIL_DIR, ignore_errors=True)
        connexion_manuelle(pw, identifiant, mot_de_passe)

    # 1) Profil dédié (session déjà créée par --connexion)
    if PROFIL_DIR.exists():
        ctx, page = lancer_brave(pw, headless, user_data_dir=PROFIL_DIR)
        holder["ctx"] = ctx
        aller_accueil(page)
        if detecter_verification(page):
            raise VerificationRequise()
        if est_connecte(page):
            log("Session active : compte Instagram détecté (profil dédié).")
            return page
        log("Session du profil dédié expirée.")
        ctx.close()
        holder["ctx"] = None

    # 2) Profil Brave existant (compte déjà connecté dans Brave) - processus recommandé
    if brave_dir.exists() and not _brave_profile_verrouille(brave_dir):
        log(f"Tentative d'utilisation du compte Instagram déjà connecté dans Brave ({brave_profile_dir})...")
        try:
            ctx, page = lancer_brave(pw, headless, user_data_dir=brave_dir, profile_directory=brave_profile_dir)
            holder["ctx"] = ctx
            aller_accueil(page)
            if detecter_verification(page):
                raise VerificationRequise()
            if est_connecte(page):
                log("Session active : compte Instagram trouvé dans Brave.")
                return page
            ctx.close()
            holder["ctx"] = None
            log("Aucun compte Instagram connecté trouvé dans le profil Brave par défaut.")
        except SystemExit as e:
            # profil verrouillé/inutilisable -> on enchaîne sur la connexion manuelle
            holder["ctx"] = None
            log(str(e))
    elif brave_dir.exists():
        log("Profil Brave détecté mais verrouillé (Brave ouvert). Fermez Brave pour le réutiliser, ou utilisez --connexion.")

    # 3) Connexion manuelle (profil dédié)
    connexion_manuelle(pw, identifiant, mot_de_passe)
    ctx, page = lancer_brave(pw, headless, user_data_dir=PROFIL_DIR)
    holder["ctx"] = ctx
    aller_accueil(page)
    if detecter_verification(page):
        raise VerificationRequise()
    if not est_connecte(page):
        raise SessionExpiree()
    log("Session active : compte Instagram détecté.")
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


def traiter_posts_visibles(page, libs: dict, taux: float, dry_run: bool, cible: int) -> None:
    for _ in range(2):  # au plus 2 posts par cycle de défilement
        if ETAT["likes"] >= cible:
            return
        if not page.evaluate(JS_MARQUER_POST):
            return
        post = page.locator('article[data-imh="en-cours"]').first
        try:
            if random.random() < taux:
                res = tenter_like(page, post, libs, dry_run)
                if res in ("aime", "simule"):
                    ETAT["likes"] += 1
                    log(f"Like {'simulé' if res == 'simule' else 'effectué'} ({ETAT['likes']}/{cible}).")
                elif res == "echec":
                    log("Bouton like introuvable/illisible après 2 essais : post suivant.")
                page.wait_for_timeout(random.randint(800, 2500))
        finally:
            page.evaluate(JS_TERMINER_POST)


def boucle_principale(page, args, cible: int, duree_max: int) -> str:
    taux = random.uniform(*TAUX_LIKE)
    libs = LIBELLES[detecter_langue(page)]
    log(f"Objectif : {cible} likes max, {duree_max // 60} min max, taux de like ≈ {taux:.0%}"
        f"{' [DRY-RUN]' if args.dry_run else ''}.")
    dernier_reload = time.monotonic()
    while True:
        if temps_ecoule() >= duree_max:
            return "duree_max_atteinte"
        if ETAT["likes"] >= cible:
            return "objectif_likes_atteint"
        verifier_etat_page(page)
        gerer_popups(page)
        defiler_un_peu(page)
        ETAT["scrolls"] += 1
        log_progression()
        traiter_posts_visibles(page, libs, taux, args.dry_run, cible)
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
        description="IMHuman — navigation automatique du fil Instagram d'un compte réel (Brave).",
        epilog=(
            "Exemples:\n"
            "  ./lancer.sh --connexion                 connexion dans le profil dédié\n"
            "  ./lancer.sh --use-brave-profile         utilise le compte déjà connecté dans Brave\n"
            "  ./lancer.sh                             lance la session (profil dédié)\n"
            "  ./lancer.sh --dry-run --show-window     test visible sans liker\n"
            "\n"
            "Note: --use-brave-profile nécessite que Brave soit complètement fermé.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--show-window", action="store_true", help="affiche la fenêtre Brave (headless=False)")
    p.add_argument("--panel", action="store_true", help="petit tableau de bord Tkinter")
    p.add_argument("--connexion", action="store_true", help="efface le profil dédié et force une connexion manuelle")
    p.add_argument("--use-brave-profile", action="store_true",
                   help="utilise le profil Brave existant du système (compte déjà connecté dans Brave)")
    p.add_argument("--brave-profile-directory", default="Default",
                   help="nom du profil Brave à utiliser avec --use-brave-profile (défaut: Default)")
    p.add_argument("--dry-run", action="store_true", help="simule les likes sans les effectuer")
    p.add_argument("--username", default="", help="identifiant Instagram (utilisé avec --connexion)")
    p.add_argument("--password", default="", help="mot de passe Instagram (utilisé avec --connexion)")
    args = p.parse_args()

    # SIGTERM traité comme Ctrl+C → fermeture propre du navigateur
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))

    stats = charger_stats()
    restant = PLAFOND_QUOTIDIEN - likes_du_jour(stats)
    if restant <= 0 and not args.dry_run:
        log(f"Plafond quotidien atteint ({PLAFOND_QUOTIDIEN} likes) : aucune action aujourd'hui.")
        return 0
    cible = random.randint(*CIBLE_LIKES)
    if not args.dry_run:
        cible = min(cible, restant)
    duree_max = random.randint(DUREE_MAX_MIN[0] * 60, DUREE_MAX_MIN[1] * 60)

    if args.panel:
        lancer_panel()

    ETAT["debut"] = time.monotonic()
    motif, code = "inconnu", 0
    holder = {"ctx": None}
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
                log("Session non connectée. Relancez avec --connexion.")
            except KeyboardInterrupt:
                motif = "interruption_utilisateur"
                log("Interruption (Ctrl+C) : fermeture propre du navigateur…")
            except PWError as e:
                motif, code = "erreur_playwright", 1
                log(f"Erreur Playwright : {str(e).splitlines()[0]}")
            finally:
                try:
                    if holder["ctx"]:
                        holder["ctx"].close()  # préserve le profil sans corruption
                except Exception:
                    pass
    except (KeyboardInterrupt, EOFError):
        motif = "interruption_utilisateur"
    except SystemExit as e:
        motif = "arret"
        code = e.code if isinstance(e.code, int) else 1
        if e.code:
            log(str(e))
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
