# Arbitrage Bordeaux — Plateforme Modulaire Conforme CGU

Plateforme Python modulaire et **100 % conforme aux CGU** (zéro scraping web, zéro contournement anti-bot/CAPTCHA) conçue pour l'arbitrage local à Bordeaux / Talence :

- **Socle commun (`src/common/`)** : configuration typée, base SQLite partagée (déduplication multi-modules, journal de Paper Trading, inventaire/comptabilité unifiée, Stop-Loss Stock, export CSV Excel FR) et notificateur Telegram Bot API.
- **Module A (`src/pc_partout/`)** : Achat-revente par démontage (*Part-Out*) de PC Gamer d'occasion à Bordeaux / Talence (anomalie fin 2026 sur la RAM DDR5 et les GPU RTX 40/50).
- **Module B (`src/domains_fr/`)** : Veille & Audit Automatisé de Noms de Domaine Expirés SEO `.fr` (KifDom / WebExpire / Milodomain → Flipio / agences SEO, 0 colis, 0 livre de police).

---

## 1. Architecture du dépôt

```text
arbitrage-bordeaux/
├── config/prices_ref.json       # Cotes conservatrices déc. 2026, règles fiscales & SSD NVMe
├── .env.example                 # Template identifiants IMAP, Gemini, Telegram, URSSAF, eBay API
├── src/
│   ├── common/                  # Socle partagé (Module A + futur Module B)
│   │   ├── config.py            # Chargement typé .env + prices_ref.json
│   │   ├── db.py                # SQLite: dédup, Paper Trading, inventaire/compta, Stop-Loss, CSV
│   │   └── notifier.py          # Client Telegram Bot API (sendMessage + alertes Stop-Loss)
│   └── pc_partout/              # Module A — PC Gamer Part-Out Bordeaux
│       ├── models.py            # Schémas Pydantic (RawListing, PCPartsEstimate, FinancialBreakdown)
│       ├── calculator.py        # Calculateur 100 % déterministe (Decimal) + red flags + seuils
│       ├── imap_watcher.py      # Lecteur IMAP natif des alertes email Leboncoin (imaplib)
│       ├── dealabs_rss.py       # Lecteur RSS officiel public Dealabs (feedparser)
│       ├── ebay_browse.py       # Client officiel eBay Browse API (optionnel, 5 000 appels/j)
│       ├── analyzer.py          # Extraction structurée Gemini (google-genai) + calculator.py
│       ├── formatter.py         # Formatage Telegram HTML + checklist tests terrain
│       ├── listing_helper.py    # CLI brouillons SEO eBay Pro (<= 80 car.) & Leboncoin Bordeaux
│       └── runner.py            # CLI principal (`pc-partout`) : watch, paper-report, stop-loss, inventory
│   └── domains_fr/              # Module B — Domaines expirés SEO .fr (AFNIC/INPI compliant)
│       ├── models.py            # Schémas Pydantic (RawDomainCandidate, WaybackAuditResult, DomainAuditEstimate)
│       ├── ingestor.py          # Import CSV/TXT KifDom/WebExpire/Milodomain + alertes IMAP
│       ├── wayback_checker.py   # Audit historique Wayback CDX (anti-spam 301/casino/pharma/CJK)
│       ├── trademark_checker.py # Audit anti-marque déposée (heuristique + API INPI + lien 1-clic)
│       ├── scorer.py            # Scoring sémantique Gemini + calculateur fiscal TTC/URSSAF déterministe
│       ├── formatter.py         # Alerte Telegram HTML + liens 1-clic INPI & Wayback
│       └── runner.py            # CLI principal (`domains-fr`) : audit, paper-report, stop-loss, inventory
└── tests/                       # Suite pytest complète (48 tests hors ligne, zéro appel réseau)
```

---

## 2. Modèle Économique & Fiscal Codé (France Décembre 2026)

Tous les calculs d'euros sont exécutés en **Python déterministe (`Decimal`)** dans `src/pc_partout/calculator.py` — le LLM n'effectue jamais de calcul fiscal.

| Paramètre | Règle appliquée |
|---|---|
| **Canal 1 — LBC Main propre Bordeaux** | GPU + bloc résiduel (Boîtier + Alim + SSD) : **0 % commission, 0 € port** |
| **Canal 2 — eBay Pro #175673** | Kit RAM DDR5 + Bundle CPU/CM : `7,85 % HT × 1,20` (autoliquidation TVA 20 %) = **9,42 % TTC + 0,42 €** par vente (base = `prix + port facturé`) + Mondial Relay (`4,15 €` RAM / `5,99 €` CPU+CM) |
| **URSSAF Micro-BIC ACRE 2026** | **9,415 %** sur **100 % du CA brut encaissé (ports facturés inclus)** — configurable (`12,415 %` post-ACRE, `+1 %` si `VERSEMENT_LIBERATOIRE=true`) |
| **Prix d'Achat Max (`PA_max`)** | `0,63 × somme_cotes_conservatrices` |
| **Bénéfice net exact** | `CA_brut - PA - frais_eBay_TTC - ports - URSSAF` |
| **Filtre anti-spam Telegram** | Envoi **uniquement** si `benefice_net >= 180 €` **ET** `confidence_0_to_10 >= 7` |
| **Règle SSD NVMe (fin 2026)** | Baisse NAND : plafonnement conservateur (max `45 €/To`) + alerte écoulement **< 7 jours** |
| **Stop-Loss Stock** | Automatique à **J+10 (`-8 %`)** et **J+21 (liquidation au point mort exact)** |

---

## 3. Installation & Tests

```bash
cd ~/Documents/Projects/arbitrage-bordeaux
source .venv/bin/activate

# Lancer toute la suite de tests unitaires
pytest -v

# Lancer le dry-run simulé complet (affiche un exemple d'alerte Telegram)
pc-partout watch --dry-run
```

---

## 4. Guide Pas-à-Pas : Les 15 Recherches Sauvegardées Leboncoin (Bordeaux / Talence 30 km)

Connectez-vous sur Leboncoin avec l'email dédié aux alertes (ou redirigez les emails `leboncoin.fr` vers cette boîte), réglez le filtre géographique sur **Talence (33400) — rayon 30 km** (couvre Bordeaux, Pessac, Mérignac, Bègles, Gradignan, Villenave-d'Ornon, Cenon, Lormont, Bruges, Eysines, Le Bouscat), catégorie **Informatique / Ordinateurs**, **Particuliers uniquement**, et activez **« Alerte par e-mail (instantanée) »** sur chacune des 15 recherches suivantes :

| # | Recherche exacte à sauvegarder | Prix min–max | Objectif / Typo ciblée |
|---|---|---|---|
| 1 | `pc gamer ddr5` | 450 – 1 600 € | Cœur de cible anomalie DDR5 |
| 2 | `pc gamer rtx 4070` | 450 – 1 200 € | RTX 4070 / 4070 Super |
| 3 | `pc gamer rtx 4080` | 700 – 1 700 € | RTX 4080 / 4080 Super |
| 4 | `pc gamer rtx 5070` | 650 – 1 900 € | RTX 5070 / 5070 Ti |
| 5 | `pc gamer rtx 5080` | 1 100 – 2 400 € | RTX 5080 haut de gamme |
| 6 | `pc gamer rx 7800` | 400 – 1 100 € | RX 7800 XT / 7900 |
| 7 | `ryzen 7800x3d` | 450 – 1 800 € | Plateforme AM5 DDR5 garantie |
| 8 | `b650 pc` | 400 – 1 600 € | Cartes mères AM5 (implique DDR5) |
| 9 | `tour gamer 32go` | 400 – 1 500 € | Tours complètes souvent mal titrées |
| 10 | `pc gammer` | 300 – 1 500 € | **Faute d'orthographe courante** (peu de concurrence) |
| 11 | `cart grafique` | 200 – 1 400 € | **Faute d'orthographe courante** |
| 12 | `ordinteur gamer` | 300 – 1 500 € | **Faute d'orthographe courante** |
| 13 | `rtx4070` | 350 – 1 300 € | **Sans espace** (oublié par la plupart des filtres) |
| 14 | `ddr 5` | 200 – 1 600 € | **Avec espace** (souvent raté par `ddr5`) |
| 15 | `boitier gamer rtx` | 350 – 1 600 € | Vendeurs décrivant leur tour comme un « boîtier » |

> **Astuce pro :** Gardez la boîte email dédiée **exclusivement** pour ces 15 alertes Leboncoin (aucune newsletter). Chaque email arrive en 1 à 3 minutes et est lu proprement par `imaplib`.

---

## 5. Configuration des Accès (IMAP, Gemini, Telegram)

1. Copiez le fichier de configuration :
   ```bash
   cp .env.example .env
   ```
2. **Mot de passe d'application IMAP (Gmail recommandé)** :
   - Créez une adresse Gmail dédiée (ex. `alertes.bordeaux.pc@gmail.com`).
   - Activez **IMAP** dans Gmail (`Paramètres > Transfert et POP/IMAP`).
   - Activez la **Validation en deux étapes** dans votre compte Google (`myaccount.google.com/security`).
   - Allez sur **Mots de passe des applications** (`myaccount.google.com/apppasswords`), créez une app nommée `arbitrage-bordeaux`, puis copiez les 16 caractères dans `IMAP_PASSWORD` (sans jamais utiliser votre vrai mot de passe Gmail).
3. **Clé API Google Gemini (Free Tier)** :
   - Créez une clé sur Google AI Studio (`aistudio.google.com/apikey`).
   - Renseignez `GEMINI_API_KEY` et `GEMINI_MODEL=gemini-3.5-flash-lite` dans `.env`.
4. **Bot Telegram** :
   - Parlez à `@BotFather` -> `/newbot` -> récupérez `TELEGRAM_BOT_TOKEN`.
   - Envoyez un premier message à votre bot, puis récupérez votre `TELEGRAM_CHAT_ID` via `https://api.telegram.org/bot<TOKEN>/getUpdates`.

---

## 6. Commandes Quotidiennes & Paper Trading 48–72h

```bash
source .venv/bin/activate

# 1. Test unique immédiat (1 cycle IMAP + Dealabs RSS) en Paper Trading
pc-partout watch --once --paper-trading

# 2. Lancement continu 48h en Paper Trading (intervalle 60s, journalisé en SQLite)
pc-partout watch --paper-trading --interval 60

# 3. Consulter le bilan réel après 48-72h de Paper Trading
pc-partout paper-report --hours 72

# 4. Passage en mode réel après validation du flux
pc-partout watch --live --interval 60

# 5. Vérifier le Stop-Loss Stock (J+10 -8 %, J+21 point mort, SSD < 7j) + notif Telegram
pc-partout stop-loss --notify

# 6. Générer des brouillons SEO eBay Pro (<= 80 car.) + Leboncoin Bordeaux
pc-listing --component "Kit RAM DDR5 Corsair Vengeance" --specs "32 Go 6000 MHz CL30" --price 310

# 7. Comptabilité & Export CSV Excel FR
pc-partout inventory add-lot --title "PC Talence RTX 4070 Super" --pa 800 --minutes 60
pc-partout inventory add-item --lot-id 1 --label "RTX 4070 Super" --category gpu --channel lbc_hand --price 500 --allocated-pa 350
pc-partout inventory sell-item --item-id 1 --sale-price 500 --minutes 20
pc-partout inventory summary
pc-partout inventory export-csv --output exports/compta_2026_12.csv
```

---

## 7. Optionnel : Activer `eBay Browse API` (5 000 appels/jour gratuits)

1. Créez un compte développeur sur `developer.ebay.com` et générez des identifiants **Production** (`Client ID` + `Client Secret`).
2. Activez `EBAY_API_ENABLED=true` dans `.env`.
3. Testez le proxy légal de cote vendue (`10e percentile offres actives BIN - 12 %`) :
   ```bash
   pc-partout ebay-quote --query "DDR5 32Go 6000"
   ```

---

## 8. Module B — Domaines Expirés SEO `.fr` (Routine quotidienne 10 min)

### Modèle économique & fiscal (France 2026–2027)
- **Franchise en base de TVA :** prix d'achat réel = **TTC** (`prix_HT × 1,20`, ex. mise de départ `30 € HT = 36 € TTC`).
- **Commission revente :** `0 %` par défaut sur **Flipio** / vente directe B2B agences SEO (configurable à `8 %` via `DOMAINS_RESALE_FEE_RATE=0.08`).
- **URSSAF Micro-BIC ACRE :** `9,415 %` du CA brut (`12,415 %` post-ACRE).
- **Enchère maximale exacte :** `PA_max_TTC = CA_conservateur × (1 - commission - 0,09415) - 75 €` *(le bot affiche aussi `PA_max_HT = PA_max_TTC / 1,20` pour saisir directement sur KifDom/WebExpire)*.
- **Filtre anti-spam & anti-cybersquatting :** aucune alerte Telegram si **marque déposée bloquante (INPI / notoire)**, **spam Wayback (301 massives, casino, pharma, adulte, CJK)**, gain net `< 75 €`, ou score `< 7/10`.

### Routine quotidienne de 10 minutes (`KifDom` / `WebExpire` / `Milodomain` → `Flipio`)
1. **09h00 — Récupérer les candidats du jour (2 min)** :
   - Téléchargez la liste filtrée `.fr` du jour en CSV/TXT depuis **KifDom**, **WebExpire** ou **Milodomain** *(ou recevez leurs alertes quotidiennes par email lues par `--imap`)*.
2. **09h02 — Lancer l'audit automatisé (2 min)** :
   ```bash
   source .venv/bin/activate
   # Dry-run simulé (5 domaines fictifs)
   domains-fr audit --dry-run

   # Audit d'un CSV téléchargé (en mode Paper Trading 7 jours au début)
   domains-fr audit --input ~/Téléchargements/drops_fr.csv --paper-trading

   # Ou via les alertes emails quotidiennes (KifDom / WebExpire / Milodomain)
   domains-fr audit --imap --paper-trading
   ```
3. **09h05 — Validation humaine finale sur les pépites Telegram (3 min)** :
   - Cliquez sur le **lien 1-clic INPI (`data.inpi.fr`)** présent dans l'alerte Telegram pour confirmer **0 marque déposée active** dans les classes concernées.
   - Cliquez sur le **lien Wayback Machine** pour jeter un œil rapide à 2 captures visuelles.
4. **09h08 — Poser l'enchère plafonnée (3 min)** :
   - Sur **WebExpire** (enchère Vickrey : vous payez le `2e prix + 10 €`) ou **KifDom / Milodomain**, posez votre enchère maximale **strictement ≤ `PA_max_HT`** indiqué par le bot.
5. **Revente rapide (15–30 jours) & Stop-Loss** :
   - Listez dès réception sur **Flipio (0 % commission)** + prospection directe agences SEO / éditeurs de sites.
   - Suivez la compta unifiée **Bot A + Bot B** et les alertes **Stop-Loss J+15 (`-8 %`) / J+30 (point mort)** :
   ```bash
   # Calibration Paper Trading 7 jours
   domains-fr paper-report --hours 168

   # Gestion inventaire domaines & bilan unifié micro-entreprise (Bot A + Bot B)
   domains-fr inventory add-domain --domain renovation-gironde.fr --pa-ttc 54 --listed-price 260 --platform webexpire
   domains-fr inventory sell-domain --item-id 1 --sale-price 240 --minutes 15
   domains-fr inventory summary --global
   domains-fr inventory export-csv --global --output exports/compta_globale_2026.csv

   # Stop-Loss J+15 / J+30
   domains-fr stop-loss --notify
   ```

> **Automatisation cloud (`cron-job.org`) :** le workflow [.github/workflows/domains_fr_cron.yml](.github/workflows/domains_fr_cron.yml) est déjà prêt en `workflow_dispatch` (mêmes Secrets GitHub que Bot A, URL API `/workflows/domains_fr_cron.yml/dispatches`, body `{"ref":"main","inputs":{"mode":"audit-imap"}}`).


