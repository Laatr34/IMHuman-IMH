# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte réel**.
Défile, like de façon limitée/aléatoire, puis s'arrête. Aucun commentaire/publication/abonnement.

## Fonctionnalités
- Dashboard (Tkinter) : **Dashboard / Statistiques / Configuration / Logs / Aide**
- Config GUI : max likes/scrolls session, durée, likes consécutifs, limites quotidiennes likes+scrolls (`undefined` = infini), mode, navigateur
- Navigateurs supportés (si installés) : **Brave, Chrome/Chromium, Firefox**
- Session navigateur dédiée à l’app (pas la session principale), réutilise la connexion Instagram locale
- Arrêts sûrs : durée/limites/plafonds quotidiens/Ctrl+C/vérification sécurité Instagram

## Lancer (source)
```bash
./lancer.sh                 # ouvre le dashboard
./lancer.sh --config        # dashboard sur Configuration
./lancer.sh --run           # lance directement avec la config
./lancer.sh --run --browser chrome --only-scroll --show-window
./lancer.sh --help
```

## Linux (binaire / paquet)
Release Linux (build GitHub Actions) : `latest-linux` (binaire + `.sh` + `.deb` + `install.sh`).

```bash
# exécutable direct
chmod +x imhuman-linux-x64
./imhuman-linux-x64

# ou install système
sudo bash install.sh
imhuman

# Debian/Ubuntu
sudo dpkg -i imhuman_*_amd64.deb
imhuman
```

Sur Arch/Fedora/autres : utiliser le binaire `imhuman-linux-x64` (ou `install.sh`).

## Notes
- Connecte-toi d’abord à Instagram dans le navigateur choisi.
- `Ctrl+C` / arrêt : ferme la session navigateur ouverte par l’app.
- Fichiers locaux (ignorés git) : `config_instagram.json`, `stats_instagram.json`, `browser_session_profile/`.
