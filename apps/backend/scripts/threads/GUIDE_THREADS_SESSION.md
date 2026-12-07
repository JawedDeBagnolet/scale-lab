# Extraction de session Threads

## Contexte

Le bearer Threads est **different** du bearer IG. Meme format `IGT:2:{base64}` mais contenu different :
- Le `ds_user_id` dans le token est le **Threads PK** (pas le IG PK)
- Le `sessionid` est specifique a Threads
- L'App-ID est `1546306509211461` (IG = `124024574287414`)

L'extraction se fait via **Frida** : on lit directement le token depuis la memoire de l'app Threads sur l'iPhone.

---

## Architecture

```
iPhone (jailbreake)                    VPS / Mac
+---------------------------+          +---------------------------+
| frida-server              |  <----   | frida-tools (client)      |
| port 27042 (0.0.0.0)      |  WiFi    |                           |
|                           |  ou      | frida_extract_bearer.js   |
| Threads app               |  tunnel  | extract_threads_session.sh|
| (com.burbn.barcelona)     |          |                           |
+---------------------------+          +---------------------------+
                                              |
                                              v
                                       /root/threads_tokens/{pk}.json
                                              |
                                              v
                                       th_scraper.py (from_token_file)
```

---

## Prerequis

### Sur l'iPhone
- Jailbreak actif (palera1n / dopamine)
- frida-server installe (`dpkg -i re.frida.server_*.deb`)
- Binaire a : `/private/preboot/.../procursus/usr/sbin/frida-server`
- Threads app installe et connecte au compte

### Sur le VPS (ou Mac)
- `pip3 install frida-tools` (version compatible avec le serveur)
- Scripts dans `apps/backend/scripts/threads/`

### Tunnel (si VPS, pas WiFi direct)
Ajouter au tunnel reverse SSH de l'iPhone :
```bash
-R 27042:localhost:27042
```
Dans le fichier `/var/jb/Library/LaunchDaemons/com.tunnel.vps.plist` sur l'iPhone, ajouter apres les autres `-R` :
```
<string>-R</string>
<string>27042:localhost:27042</string>
```

---

## Procedure pas a pas

### 1. Lancer frida-server sur l'iPhone

```bash
# Via SSH (WiFi direct)
ssh root@192.168.1.20

# Lancer en ecoute sur toutes les interfaces
killall frida-server 2>/dev/null
/private/preboot/068CD1E07DA5BED726FFA606E4F0BC0F5D27F1582F6493ACA4B743876A5F2A480ADE2610525064DCE75AAA381E66786A/jb-YY9wYUkT/procursus/usr/sbin/frida-server -l 0.0.0.0 -D &

# Si "Address already in use" → c'est deja lance, c'est bon
```

**Important** : `-l 0.0.0.0` pour ecouter sur toutes les interfaces. Sans ca, Frida n'ecoute que sur localhost et n'est pas joignable en WiFi.

### 2. Verifier la connexion

```bash
# Depuis le Mac (WiFi direct)
frida-ps -H 192.168.1.20 | grep Threads

# Depuis le VPS (via tunnel)
frida-ps -H 127.0.0.1 | grep Threads
```

Doit afficher : `XXXX  Threads`

### 3. Ouvrir Threads sur l'iPhone

L'app doit etre ouverte ET connectee au compte dont on veut le bearer. Verifier que le feed s'affiche.

### 4. Extraire le bearer

**Methode automatique (recommandee) :**
```bash
cd /root/scale-lab/apps/backend/scripts/threads

# Via WiFi direct
./extract_threads_session.sh -H 192.168.1.20

# Via tunnel
./extract_threads_session.sh
```

**Methode manuelle :**
```bash
# Extraire le bearer
frida -H 192.168.1.20 -n Threads -l frida_extract_bearer.js -q

# Output :
# BEARER_JSON:{"bearer":"Bearer IGT:2:...","ds_user_id":"77561764106",...}
# [+] Bearer captured for @cassiexgarcia619 (pk=77561764106)
```

### 5. Recuperer le mid

Le `mid` (Machine ID) n'est pas dans le bearer. On le recupere en faisant un appel API — le serveur le renvoie dans le header `ig-set-x-mid` :

```bash
curl -s -D- -o/dev/null \
  "https://i.instagram.com/api/v1/accounts/current_user/?edit=true" \
  -H "Authorization: Bearer IGT:2:eyJ..." \
  -H "X-IG-App-ID: 1546306509211461" \
  -H "User-Agent: Barcelona 457.0.0.35.70 (iPhone10,6; ...)" \
  -b "sessionid=XXXXX;ds_user_id=77561764106" \
  2>&1 | grep -i "ig-set-x-mid"

# Output : ig-set-x-mid: axcg8gAAAAFCxuSbJqmPM5jcLmf3
```

Le script `extract_threads_session.sh` fait ca automatiquement.

### 6. Verifier le token

```bash
# Test rapide : profil du compte
curl -s "https://i.instagram.com/api/v1/users/77561764106/info/" \
  -H "Authorization: Bearer IGT:2:eyJ..." \
  -H "X-IG-App-ID: 1546306509211461" \
  -H "User-Agent: Barcelona 457.0.0.35.70 (iPhone10,6; ...)" \
  | python3 -m json.tool | head -10

# Test : search
curl -s "https://i.instagram.com/api/v1/users/search/?q=zuck&count=3" \
  -H "Authorization: ..." -H "X-IG-App-ID: 1546306509211461" \
  -H "User-Agent: Barcelona ..." \
  | python3 -c "import sys,json; [print(u['pk'],u['username']) for u in json.load(sys.stdin)['users'][:5]]"

# Test : posts d'un user
curl -s "https://i.instagram.com/api/v1/text_feed/63055343223/profile/" \
  -H "Authorization: ..." -H "X-IG-App-ID: 1546306509211461" \
  -H "User-Agent: Barcelona ..." \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print('threads:',len(d.get('threads',[])))"

# Test : following (necessite cookies)
curl -s "https://i.instagram.com/api/v1/friendships/63055343223/following/?count=5" \
  -H "Authorization: ..." -H "X-IG-App-ID: 1546306509211461" \
  -H "User-Agent: Barcelona ..." \
  -H "X-IG-Device-ID: A914A5B3-..." \
  -b "sessionid=XXXXX;ds_user_id=77561764106" \
  | python3 -c "import sys,json; [print(u['username']) for u in json.load(sys.stdin).get('users',[])]"
```

### 7. Redemarrer l'API

```bash
systemctl restart scalelab-api
```

Le `th_scraper.py` charge automatiquement les tokens depuis `/root/threads_tokens/`.

---

## Donnees recuperees

| Donnee | Source | Necessaire pour |
|--------|--------|-----------------|
| bearer (Authorization) | Frida (memoire ObjC) | Tous les appels |
| ds_user_id (Threads PK) | Frida (dans le bearer) | Identification |
| username | Frida (objet user) | Verification |
| user_agent | Frida (NSUserDefaults "UserAgent") | Authentification |
| device_id | Frida (NSUserDefaults "kFBFamilyDeviceIDBackupKey") | Header X-IG-Device-ID |
| sessionid | Decode base64 du bearer | Cookie pour following/etc |
| mid | Appel API → header `ig-set-x-mid` | Cookie/header X-MID |
| rur | Appel API → header `ig-set-ig-u-rur` | Routing |
| csrftoken | Non recupere (pas necessaire en lecture) | POST uniquement |
| app_id | Constante : `1546306509211461` | Header X-IG-App-ID |

---

## Format du fichier token

`/root/threads_tokens/{threads_pk}.json` :

```json
{
  "bearer": "Bearer IGT:2:eyJkc191c2VyX2lkIjoiNzc1NjE3NjQxMDYi...",
  "ds_user_id": "77561764106",
  "username": "cassiexgarcia619",
  "device_id": "A914A5B3-FB50-4BC9-B25C-7751D74BA456",
  "user_agent": "Barcelona 457.0.0.35.70 (iPhone10,6; iOS 16_7_16; fr_FR; fr; scale=3.00; 1125x2436; 1120612652)",
  "app_id": "1546306509211461",
  "mid": "axcg8gAAAAFCxuSbJqmPM5jcLmf3",
  "rur": "NHA,77561764106,...",
  "captured_at": "2026-12-07T19:34:42.077Z"
}
```

---

## Endpoints Threads API

| Endpoint | Methode | Cookies | Status |
|----------|---------|---------|--------|
| `/api/v1/users/{pk}/info/` | GET | Non | OK |
| `/api/v1/users/search/?q=` | GET | Non | OK |
| `/api/v1/text_feed/{pk}/profile/` | GET | Non | OK |
| `/api/v1/feed/text_post_app_timeline/` | GET | Non | OK |
| `/api/v1/friendships/{pk}/following/` | GET | Oui (sessionid, ds_user_id) | OK |
| `/api/v1/accounts/current_user/` | GET | Oui | OK |
| `/api/v1/media/{pk}/comments/` | GET | - | 404 (pas dispo Threads) |
| `/api/v1/text_feed/{pk}/replies/` | GET/POST | - | fail (format inconnu) |

### Metriques par post (dans text_post_app_info)

- `like_count` : likes
- `direct_reply_count` : reponses/commentaires (nombre)
- `repost_count` : reposts
- `quote_count` : citations
- `share_count` : partages
- `view_count` : **non disponible** (visible uniquement par l'auteur dans l'app)

---

## Differences bearer IG vs Threads

| | IG | Threads |
|--|-------|---------|
| Format | `IGT:2:{base64}` | `IGT:2:{base64}` |
| ds_user_id | IG PK (ex: `24061038378`) | Threads PK (ex: `77561764106`) |
| App-ID | `124024574287414` | `1546306509211461` |
| User-Agent | `Instagram 457.1.0 (...)` | `Barcelona 457.0.0.35.70 (...)` |
| Extraction | ScaleTweak (auto, plist) | Frida (memoire ObjC) |
| Stockage | DB `comptes.session_data` | Fichier `/root/threads_tokens/` |

---

## Troubleshooting

### frida-server: "Address already in use"
Deja lance. Verifier avec `frida-ps -H <ip>`.

### frida-ps: "Operation timed out"
frida-server ecoute sur localhost. Relancer avec `-l 0.0.0.0`.

### frida-ps: "unable to connect"
- iPhone pas joignable (WiFi off, VPN, sleep)
- Tunnel SSH down (si mode tunnel)

### "[-] No coordinator found"
L'arbre ObjC a change (mise a jour Threads). Le script affiche les ivars du delegate pour trouver le nouveau nom.

### "[-] No bearer found"
Le chemin `session → authHeaderManager → authHeaders` a change. Le script affiche les ivars session pour debug.

### Process crashed pendant Frida
Ne pas utiliser `ObjC.enumerateLoadedClassesSync()` — trop lourd, crash l'app. Les scans memoire lourds aussi.

### Le hook NSMutableURLRequest ne capture rien
Normal. Meta/Facebook utilise son propre stack reseau C++, pas NSURLSession. La methode qui marche est la navigation ObjC directe (pas le hooking HTTP).
