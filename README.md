# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte de test** (profil `./instagram_profile`).
Défile `/`, aime ~20-30 % des posts, s'arrête seul. Aucun commentaire, aucune publication, aucun abonnement.

## Utilisation

```bash
./lancer.sh                 # installe les dépendances au premier lancement, puis démarre
./lancer.sh --dry-run       # simule les likes
./lancer.sh --show-window   # affiche Chromium
./lancer.sh --panel         # petit tableau de bord Tkinter
./lancer.sh --connexion     # efface le profil et force une connexion manuelle
```

Premier lancement : si la session est absente, une fenêtre Chromium s'ouvre (écran requis) ; connectez-vous
au compte de test, puis appuyez sur Entrée dans le terminal. Sur un serveur SSH sans écran, connectez-vous
sur une autre machine et copiez `./instagram_profile`.

Arrêts : 15-25 min, 15-20 likes, plafond quotidien (`PLAFOND_QUOTIDIEN` dans `main.py`, 40 par défaut),
vérification de sécurité Instagram (arrêt immédiat, validation manuelle requise), Ctrl+C.
Statistiques : `stats_instagram.json` (écrit en fin de session).

> Les sélecteurs `aria-label` n'ont pas été validés sur l'interface Instagram réelle (signalé dans le code).

## Compiler l'exécutable Linux (PyInstaller)

Chromium n'est **pas** un module Python : PyInstaller ne le trouve pas tout seul. Solution : demander à
Playwright d'installer Chromium **à l'intérieur du paquet `playwright`** (`PLAYWRIGHT_BROWSERS_PATH=0`), puis
laisser PyInstaller embarquer tout le paquet (`--collect-all playwright`). Au runtime, `main.py` définit
lui-même `PLAYWRIGHT_BROWSERS_PATH=0` quand il est « frozen », donc l'exécutable trouve son Chromium sans
rien installer sur la machine cible (Ubuntu/Debian/Arch).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PLAYWRIGHT_BROWSERS_PATH=0 playwright install chromium

pyinstaller --noconfirm --onedir --name main --collect-all playwright --collect-all playwright_stealth main.py
# → ./dist/main/main
```

- `--onedir` est **recommandé** sur PC bas de gamme : démarrage rapide et aucune extraction de ~400 Mo dans
  `/tmp` (qui peut être en RAM) à chaque lancement. Pour un seul fichier, remplacer par `--onefile`
  (démarrage plus lent, extraction temporaire à chaque exécution).
- Alternative sans `PLAYWRIGHT_BROWSERS_PATH=0` : `playwright install chromium` (dans `~/.cache/ms-playwright`)
  puis `--add-data "$HOME/.cache/ms-playwright:ms-playwright"` et exporter
  `PLAYWRIGHT_BROWSERS_PATH` vers ce dossier embarqué (`sys._MEIPASS/ms-playwright`) avant l'import.
- Compiler sur la distribution la plus **ancienne** visée (glibc). Sur la machine cible, seules les
  bibliothèques système de Chromium sont nécessaires : `lancer.sh` les installe (apt ou pacman) ;
  sur Arch : `nss atk at-spi2-core libcups libdrm libxkbcommon libxcomposite libxdamage libxfixes libxrandr mesa pango cairo alsa-lib` (+ `tk` pour `--panel`).
- `./lancer.sh` détecte `./dist/main/main` (ou `./main`) et le lance avec les options passées en argument.
