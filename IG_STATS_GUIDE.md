# Instagram Private API — Stats & Insights Reference

> Testé et validé le 01/12/2026 sur le compte `cassiexgarcia526` (ds_user_id: 30904964584)
> Account type: MEDIA_CREATOR_ACCOUNT (Creator, catégorie "Artist")

---

## 1. Architecture des appels

Toutes les requêtes passent par `https://i.instagram.com/api/v1/`.

### Headers requis (communs à tous les appels)

```
Authorization: Bearer IGT:2:<base64_token>
User-Agent: Instagram 454.1.0.0.21 (iPhone10,6; iOS 16_7_15; fr_FR; fr; scale=3.00; 1125x2436; 588848498)
X-IG-App-ID: 124024574287414
X-MID: <mid>
X-IG-Device-ID: <ig_did>
```

Ces valeurs viennent de `compte.session_data` extraite par ScaleTweak sur l'iPhone.

| Header | Source dans session_data |
|---|---|
| `Authorization` | `session_data.authorization` |
| `X-MID` | `session_data.mid` |
| `X-IG-Device-ID` | `session_data.ig_did` |

### Deux types d'endpoints

1. **REST classique** (`GET`) — `/api/v1/users/{pk}/info/`, `/api/v1/media/{pk}/info/`, `/api/v1/feed/user/{pk}/`
2. **GraphQL interne** (`POST`) — `/api/v1/ads/graphql/` avec des `doc_id` différents selon la query

---

## 2. Endpoints REST classiques

### 2.1 User Info — infos de base du compte

```
GET /api/v1/users/{ds_user_id}/info/
```

**Données récupérées :**
- `follower_count` — nombre de followers
- `following_count` — nombre d'abonnements
- `media_count` — nombre total de posts
- `total_clips_count` — nombre de reels
- `is_private`, `is_verified`, `is_business`
- `biography`, `full_name`, `profile_pic_url`
- `account_type` — 1=Personnel, 2=Business, 3=Creator

**Usage :** Snapshot quotidien des compteurs du compte.

---

### 2.2 User Feed — liste des posts

```
GET /api/v1/feed/user/{ds_user_id}/?count={count}
```

**Paramètres :**
- `count` — nombre de posts à récupérer (max ~33 par page)
- `max_id` — pagination (valeur de `next_max_id` de la réponse précédente)

**Données par post :**
- `pk` / `id` — identifiant du média (pour les autres appels)
- `code` — shortcode (pour l'URL instagram.com/reel/{code}/)
- `media_type` — 1=Photo, 2=Vidéo/Reel, 8=Carousel
- `like_count` — nombre de likes
- `comment_count` — nombre de commentaires
- `play_count` — nombre de vues (vidéos/reels)
- `taken_at` — timestamp unix de publication
- `caption.text` — texte de la légende

**Usage :** Récupérer la liste des posts avec stats basiques (likes, comments, vues).

---

### 2.3 Media Info — détails d'un post

```
GET /api/v1/media/{media_pk}/info/
```

**Données récupérées :**
- `like_count` — likes
- `comment_count` — commentaires
- `play_count` — vues (= `ig_play_count` = `content_views_count`)
- `save_count` — sauvegardes
- `reshare_count` — partages
- `taken_at` — timestamp unix
- `code` — shortcode
- `media_type` — type de média

**Usage :** Stats détaillées d'un post spécifique. Seul endpoint qui donne les **vues** (play_count), les **saves** et les **reshares**.

**Note importante :** `play_count` ≠ `reach`. play_count = nombre total de lectures (une personne peut voir plusieurs fois). reach = comptes uniques (via ads/graphql).

---

## 3. Endpoints GraphQL (ads/graphql)

### Format commun

```
POST /api/v1/ads/graphql/
Content-Type: application/x-www-form-urlencoded; charset=UTF-8
```

**Body (form-urlencoded) :**
```
surface=<surface>
doc_id=<doc_id>
locale=en_US
vc_policy=insights_policy
strip_nulls=False
strip_defaults=False
query_params=<JSON compact>
```

Le champ `query_params` est une **chaîne JSON** (pas du form-urlencoded imbriqué).

---

### 3.1 Account Insights — stats globales du compte

```
doc_id: 2449243051851783
surface: account
```

**query_params :**
```json
{
  "IgInsightsGridMediaImage_SIZE": 360,
  "activityTab": true,
  "audienceTab": true,
  "contentTab": true,
  "query_params": {
    "access_token": "",
    "id": "<ds_user_id>"
  }
}
```

**Réponse :** `data.shadow_instagram_user.business_manager`

**Données récupérées :**

| Champ | Description |
|---|---|
| `status.has_insights` | `true` si le compte a accès aux insights |
| `status.account_type` | `MEDIA_CREATOR_ACCOUNT` ou `BUSINESS` |
| **account_insights_unit** | |
| `profile_visits_metric_count` | Visites du profil (période par défaut) |
| `profile_visits_metric_delta` | Variation vs période précédente |
| `website_visits_metric_count` | Clics sur le site web |
| `email_metric_count` | Clics sur email |
| `call_metric_count` | Clics sur appel |
| `get_direction_metric_count` | Clics sur itinéraire |
| `text_metric_count` | Clics sur SMS |
| `impressions_metric_count` | Impressions totales (null si <100 followers) |
| `reach_metric_count` | Reach total (null si <100 followers) |
| **followers_unit** | |
| `followers_unit_state` | `NOT_ENOUGH_FOLLOWERS` si <100, sinon données dispo |
| `followers_delta_from_last_week` | Variation followers sur 7j |
| `gender_graph` | Répartition H/F (si >100 followers) |
| `all_followers_age_graph` | Répartition par âge |
| `followers_top_cities_graph` | Top villes |
| `followers_top_countries_graph` | Top pays |
| `week_daily_followers_graph` | Courbe followers sur 7j |
| `days_hourly_followers_graphs` | Heures d'activité des followers |
| **account_summary_unit** | |
| `posts_count` | Nombre total de posts |
| **top_posts_unit** | |
| `last_week_posts_count` | Posts publiés cette semaine |
| `week_over_week_posts_delta` | Variation vs semaine précédente |
| `top_posts.edges[]` | Liste des meilleurs posts avec reach |

**Limitations :**
- `impressions_metric_count` et `reach_metric_count` = null pour les comptes <100 followers
- `followers_unit` = vide pour les comptes <100 followers
- La période couverte semble fixe (~7 jours), pas de paramètre timeframe validé

---

### 3.2 Post Grid — insights de TOUS les posts en un seul appel

```
doc_id: 2345520318892697
surface: post_grid
```

**query_params :**
```json
{
  "IgInsightsGridMediaImage_SIZE": 480,
  "count": 200,
  "dataOrdering": "REACH_COUNT",
  "postType": "ALL",
  "timeframe": "TWO_YEARS",
  "search_base": "USER",
  "is_user": "true",
  "queryParams": {
    "access_token": "",
    "id": "<ds_user_id>"
  }
}
```

**Attention :** ici c'est `queryParams` (camelCase), pas `query_params` !

**Paramètres configurables :**

| Paramètre | Valeurs possibles |
|---|---|
| `dataOrdering` | `REACH_COUNT`, `IMPRESSIONS`, `ENGAGEMENT` |
| `postType` | `ALL`, `CAROUSEL`, `IMAGE`, `VIDEO` |
| `timeframe` | `ONE_WEEK`, `TWO_WEEKS`, `ONE_MONTH`, `THREE_MONTHS`, `SIX_MONTHS`, `ONE_YEAR`, `TWO_YEARS` |
| `count` | Nombre de posts par page (max 200) |

**Réponse :** `data.shadow_instagram_user.business_manager.top_posts_unit.top_posts.edges[]`

**Données par post :**

| Champ | Description |
|---|---|
| `node.instagram_media_id` | PK du média |
| `node.instagram_media_type` | `VIDEO`, `IMAGE`, `CAROUSEL` |
| `node.creation_time` | Timestamp unix de publication |
| `node.image.uri` | URL de la thumbnail |
| `node.inline_insights_node.state` | `AVAILABLE` si insights dispo |
| `node.inline_insights_node.metrics.reach_count` | **Reach** (comptes uniques) |
| `node.inline_insights_node.metrics.impressions.organic.value` | **Impressions** (total affichages) |
| `node.inline_insights_node.metrics.attributed_follows.organic.value` | **Follows attribués** au post |
| `node.inline_insights_node.metrics.attributed_profile_visits.organic.value` | **Visites profil** depuis ce post |
| `node.inline_insights_node.metrics.share_count.tray.value` | **Partages** en story |

**Pagination :** La réponse contient `page_info.has_next_page` et `page_info.end_cursor`. Ajouter `"cursor": "<end_cursor>"` dans query_params pour la page suivante.

**Usage :** Récupérer tous les posts avec reach/impressions en un seul appel. C'est l'appel le plus important pour le dashboard.

---

### 3.3 Post Detail — insights détaillés d'un post

```
doc_id: 3221905377882880
surface: post
```

**query_params :**
```json
{
  "query_params": {
    "access_token": "",
    "id": "<media_pk>"
  }
}
```

**Attention :** ici c'est `query_params` (snake_case), pas `queryParams` !

**Réponse :** `data.instagram_post_by_igid.inline_insights_node.metrics`

**Données récupérées :**

| Champ | Description |
|---|---|
| `reach_count` | **Reach** total (comptes uniques) |
| `reach.value` | Idem |
| `reach.follow_status.nodes[]` | Breakdown followers/non-followers (si >100 followers) |
| `impression_count` | **Impressions** totales |
| `impressions.value` | Idem |
| `impressions.surfaces.nodes[]` | **Breakdown par source** |
|   → `FEED` | Vues depuis le fil d'actualité |
|   → `PROFILE` | Vues depuis le profil |
|   → `EXPLORE` | Vues depuis Explorer |
|   → `OTHER` | Autres sources |
| `owner_profile_views_count` | **Visites du profil** générées par ce post |
| `owner_account_follows_count` | **Follows** générés par ce post |
| `share_count.tray.nodes[]` | **Partages** détaillés (stories, DM, etc.) |
| `share_count.post.nodes[]` | Partages comme post (TO_CREATOR, etc.) |
| `profile_actions.actions.nodes[]` | Actions profil (BIO_LINK_CLICKED, CALL, DIRECTION, EMAIL, TEXT) |
| `hashtags_impressions.organic.value` | Impressions via hashtags |
| `hashtags_impressions.hashtags.nodes[]` | Détail par hashtag |

**Usage :** Vue détaillée d'un post spécifique (page insights quand on clique sur un post).

---

## 4. Combinaison recommandée pour le fetch

### Fetch quotidien (cron)

1. **`users/{pk}/info/`** → snapshot `follower_count`, `following_count`, `media_count`
2. **`ads/graphql` account** (doc_id `2449243051851783`) → `profile_visits`, `website_visits`, `impressions`, `reach` (level compte)
3. **`ads/graphql` post_grid** (doc_id `2345520318892697`) → tous les posts avec reach, impressions, follows attribués
4. **`feed/user/{pk}/`** → tous les posts avec `play_count` (vues), `like_count`, `comment_count`

### Pour le détail d'un post (on-demand)

5. **`ads/graphql` post detail** (doc_id `3221905377882880`) → breakdown impressions par surface, reach par follow status
6. **`media/{pk}/info/`** → `play_count`, `save_count`, `reshare_count`

### Mapping des métriques

| Métrique | Source | Champ |
|---|---|---|
| **Vues** (plays) | `media/info` | `play_count` |
| **Comptes atteints** (reach) | `ads/graphql post_grid` | `reach_count` |
| **Impressions** | `ads/graphql post_grid` | `impressions.organic.value` |
| **Likes** | `feed` ou `media/info` | `like_count` |
| **Commentaires** | `feed` ou `media/info` | `comment_count` |
| **Saves** | `media/info` | `save_count` |
| **Partages** | `ads/graphql post_grid` | `share_count.tray.value` |
| **Follows attribués** | `ads/graphql post_grid` | `attributed_follows.organic.value` |
| **Visites profil (post)** | `ads/graphql post_grid` | `attributed_profile_visits.organic.value` |
| **Visites profil (compte)** | `ads/graphql account` | `profile_visits_metric_count` |
| **Source des vues** | `ads/graphql post detail` | `impressions.surfaces.nodes[]` |
| **Reach followers vs non** | `ads/graphql post detail` | `reach.follow_status.nodes[]` |
| **Followers** | `users/info` | `follower_count` |
| **Date publication** | `feed` ou `post_grid` | `taken_at` / `creation_time` |

---

## 5. Exemples curl

### Account insights
```bash
curl -s "https://i.instagram.com/api/v1/ads/graphql/" \
  -X POST \
  -H "Authorization: Bearer IGT:2:<TOKEN>" \
  -H "User-Agent: Instagram 454.1.0.0.21 (iPhone10,6; iOS 16_7_15; fr_FR; fr; scale=3.00; 1125x2436; 588848498)" \
  -H "X-IG-App-ID: 124024574287414" \
  -H "X-MID: <MID>" \
  -H "X-IG-Device-ID: <IG_DID>" \
  -H "Content-Type: application/x-www-form-urlencoded; charset=UTF-8" \
  --data-urlencode 'surface=account' \
  --data-urlencode 'doc_id=2449243051851783' \
  --data-urlencode 'locale=en_US' \
  --data-urlencode 'vc_policy=insights_policy' \
  --data-urlencode 'strip_nulls=False' \
  --data-urlencode 'strip_defaults=False' \
  --data-urlencode 'query_params={"IgInsightsGridMediaImage_SIZE":360,"activityTab":true,"audienceTab":true,"contentTab":true,"query_params":{"access_token":"","id":"<DS_USER_ID>"}}'
```

### Post grid (tous les posts)
```bash
curl -s "https://i.instagram.com/api/v1/ads/graphql/" \
  -X POST \
  -H "Authorization: Bearer IGT:2:<TOKEN>" \
  -H "User-Agent: Instagram 454.1.0.0.21 (iPhone10,6; iOS 16_7_15; fr_FR; fr; scale=3.00; 1125x2436; 588848498)" \
  -H "X-IG-App-ID: 124024574287414" \
  -H "X-MID: <MID>" \
  -H "X-IG-Device-ID: <IG_DID>" \
  -H "Content-Type: application/x-www-form-urlencoded; charset=UTF-8" \
  --data-urlencode 'surface=post_grid' \
  --data-urlencode 'doc_id=2345520318892697' \
  --data-urlencode 'locale=en_US' \
  --data-urlencode 'vc_policy=insights_policy' \
  --data-urlencode 'strip_nulls=False' \
  --data-urlencode 'strip_defaults=False' \
  --data-urlencode 'query_params={"IgInsightsGridMediaImage_SIZE":480,"count":200,"dataOrdering":"REACH_COUNT","postType":"ALL","timeframe":"TWO_YEARS","search_base":"USER","is_user":"true","queryParams":{"access_token":"","id":"<DS_USER_ID>"}}'
```

### Post detail
```bash
curl -s "https://i.instagram.com/api/v1/ads/graphql/" \
  -X POST \
  -H "Authorization: Bearer IGT:2:<TOKEN>" \
  -H "User-Agent: Instagram 454.1.0.0.21 (iPhone10,6; iOS 16_7_15; fr_FR; fr; scale=3.00; 1125x2436; 588848498)" \
  -H "X-IG-App-ID: 124024574287414" \
  -H "X-MID: <MID>" \
  -H "X-IG-Device-ID: <IG_DID>" \
  -H "Content-Type: application/x-www-form-urlencoded; charset=UTF-8" \
  --data-urlencode 'surface=post' \
  --data-urlencode 'doc_id=3221905377882880' \
  --data-urlencode 'locale=en_US' \
  --data-urlencode 'vc_policy=insights_policy' \
  --data-urlencode 'strip_nulls=False' \
  --data-urlencode 'strip_defaults=False' \
  --data-urlencode 'query_params={"query_params":{"access_token":"","id":"<MEDIA_PK>"}}'
```

---

## 6. Notes importantes

### Différence entre reach, impressions et vues

- **play_count** (vues) = nombre total de lectures vidéo. Une personne qui regarde 3 fois = 3 vues. Source : `media/info`.
- **impressions** = nombre de fois que le contenu a été affiché. Source : `ads/graphql`.
- **reach** (comptes atteints) = nombre de comptes **uniques** qui ont vu le contenu. Source : `ads/graphql`.
- Toujours : vues >= impressions >= reach

### Limitations connues

- **Comptes <100 followers** : `impressions_metric_count`, `reach_metric_count`, `followers_unit` (démographie) ne sont pas disponibles au niveau compte
- **Endpoint `account_organic_insights`** (`/api/v1/insights/account_organic_insights/`) : retourne 404, ne fonctionne plus. Utiliser `ads/graphql` à la place.
- **Endpoint `media_organic_insights`** (`/api/v1/insights/media_organic_insights/{pk}/`) : retourne 404, ne fonctionne plus. Utiliser `ads/graphql` à la place.
- **Cookies** : les endpoints REST (`users/info`, `media/info`, `feed`) marchent avec le Bearer token seul. Les endpoints `ads/graphql` aussi (pas besoin de Cookie header).

### Différence de casing dans query_params

- **Post grid** (doc_id `2345520318892697`) : utilise `"queryParams"` (camelCase) pour le inner dict
- **Account** (doc_id `2449243051851783`) et **Post detail** (doc_id `3221905377882880`) : utilisent `"query_params"` (snake_case) pour le inner dict
- C'est un piège ! Si le casing est mauvais, l'API retourne `missing_required_variable_value`.

---

## 7. Architecture de fetch — Scraper vs Compte propre

### Principe

Les stats IG se récupèrent de deux façons :
- **Compte scraper** (session d'un autre compte) : voit les données "publiques" d'un post (vues, likes, comments, saves, reshares, followers). Peut scraper fréquemment sans risque.
- **Compte propre** (session du compte lui-même) : accède aux données "propriétaires" (reach, impressions, attributed_profile_visits, attributed_follows, impressions par surface). Comme si l'utilisateur ouvre son dashboard insights.

### Fréquences

| Mode | Fréquence | Endpoints | Données |
|---|---|---|---|
| **Scraper** | Toutes les 15 min | `feed/user/{pk}`, `users/{pk}/info` | vues, likes, comments, saves, reshares, followers |
| **Insights propre** | 1x/jour | `ads/graphql account` + `post_grid` | reach, impressions, profile_visits, follows attribués, shares |

### Scraper — détails

- Chaque scraper fait ~20 appels tous les 15 min (3 pages feed × 5 comptes + 5 user_info)
- 80 appels/heure par scraper — safe (un utilisateur normal fait 100+ en scrollant 20 min)
- **Étaler les appels** : ne pas lancer tous les scrapers en même temps, 1 par minute
- Les scrapers sont les comptes avec `is_scraper=True` en DB

### Insights propre — détails

- 1 appel `ads/graphql account` (profile visits globales)
- 1 appel `ads/graphql post_grid` (reach, impressions, profile_visits, follows par post)
- Total : **2 appels/jour** par compte — invisible pour Meta (c'est comme ouvrir son dashboard)

### Funnel de conversion

Le but est de mesurer : **feed → profil → LP → Telegram**

Métriques de conversion par post (depuis post_grid propre) :
- **Taux d'accroche** = `reach / play_count` (% de viewers uniques)
- **Taux conversion profil** = `attributed_profile_visits / reach` (% qui visitent le profil)
- **Taux follow** = `attributed_follows / attributed_profile_visits`

### Table media_stats (snapshots)

```sql
CREATE TABLE media_stats (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    compte_id UUID NOT NULL REFERENCES comptes(id) ON DELETE CASCADE,
    media_pk VARCHAR(30) NOT NULL,        -- pk IG du post
    date DATE NOT NULL,                    -- jour du snapshot
    -- Données scraper (fraîches toutes les 15 min)
    views INT DEFAULT 0,                   -- play_count
    likes INT DEFAULT 0,
    comments INT DEFAULT 0,
    saves INT DEFAULT 0,
    reshares INT DEFAULT 0,
    -- Données propre (1x/jour)
    reach INT DEFAULT 0,                   -- comptes uniques
    impressions INT DEFAULT 0,             -- affichages
    profile_visits INT DEFAULT 0,          -- attributed_profile_visits
    follows INT DEFAULT 0,                 -- attributed_follows
    shares INT DEFAULT 0,                  -- share_count (stories/DM)
    -- Meta
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (compte_id, media_pk, date)
);
```

Le fetch scraper upsert les colonnes scraper. Le fetch insights upsert les colonnes propres.
Un même row = un snapshot complet d'un post pour un jour donné.

### Fréquence de refresh par âge du post

Pour les snapshots insights (1x/jour), la fréquence de re-fetch media/info diminue :
- **< 7 jours** : chaque run
- **7-30 jours** : tous les 3 jours
- **30-90 jours** : 1x/semaine
- **> 90 jours** : 1x/mois

Le scraper (15 min) ne fait pas cette distinction — il récupère toujours les N derniers posts du feed.

---

### Implémentation dans IGApiClient

Le client doit ajouter une méthode `_post_graphql` :

```python
async def _post_graphql(self, surface: str, doc_id: int, query_params: dict) -> dict:
    """POST to /api/v1/ads/graphql/ — used for insights."""
    import json
    data = {
        "surface": surface,
        "doc_id": str(doc_id),
        "locale": "en_US",
        "vc_policy": "insights_policy",
        "strip_nulls": "False",
        "strip_defaults": "False",
        "query_params": json.dumps(query_params, separators=(",", ":")),
    }
    headers = self._headers()
    headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    async with httpx.AsyncClient(**self._client_kwargs()) as client:
        resp = await client.post(
            f"{IG_BASE}/api/v1/ads/graphql/",
            headers=headers,
            data=data,
        )
        resp.raise_for_status()
        return resp.json()
```
