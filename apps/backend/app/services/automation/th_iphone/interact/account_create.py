"""
th_iphone/interact/account_create.py — Creation compte Threads (async).

Cree un profil Threads a partir d'un compte IG existant.
Le compte IG est deja connecte via le container partage — pas de login.

Flow reel (sans 2FA):
    1. welcome    — "Rejoindre la plateforme" → tap sur le username IG
    2. privacy    — "Configurez votre experience" → "Suivant" (public pre-selectionne)
    3. confirm    — "Confirmer et rejoindre Threads" (chargement 10-15s)
    4. suggestions — "Suggestions de suivi" → "Ignorer"
    5. feed       — succes

Usage:
    from ..interact.account_create import create_threads_account
"""

import asyncio
import time


def _detect_screen(els):
    """Detecte l'ecran actuel du flow de creation Threads."""
    all_text = " ".join([e.get("text", "").lower() for e in els])

    # Feed = succes (priorite haute)
    if "menu latéral" in all_text or "quoi de neuf" in all_text:
        return "feed"

    # Welcome — premiere page quand on ouvre Threads
    if "rejoindre la plateforme" in all_text:
        return "welcome"

    # Privacy setup — choix public/prive
    if "configurez votre expérience" in all_text:
        return "privacy"

    # Confirm & join — CGU + confirmation
    if "confirmer et rejoindre threads" in all_text:
        return "confirm"

    # Follow suggestions
    if "suggestions de suivi" in all_text:
        return "suggestions"

    # Notification popup (peut apparaitre parfois)
    if "veuillez activer les notifications" in all_text:
        return "notif_popup"

    # Save login (peut apparaitre parfois)
    if "enregistrer vos informations de connexion" in all_text:
        return "save_login"

    # Erreurs
    if "challenge" in all_text or "suspect" in all_text:
        return "checkpoint"
    if "incorrect" in all_text or "réessayer" in all_text:
        return "login_error"

    return "unknown"


async def create_threads_account(driver, navigator, username, password,
                                  totp_secret=None, code_2fa=None,
                                  private=False, log=print):
    """Cree un compte Threads a partir d'un compte IG deja connecte.

    Le container IG est partage avec Threads — pas besoin de login.
    On tape simplement sur le username pour se connecter en un clic.
    """
    start = time.time()
    stats = {
        "success": False,
        "checkpoint": False,
        "needs_2fa": False,
        "error": None,
        "duration_s": 0,
    }

    log("-> Creation compte Threads @%s" % username)

    await driver.ht.launch_app("com.burbn.barcelona")
    await driver.wait('transition')
    await asyncio.sleep(4)

    max_steps = 15
    for step in range(max_steps):
        els = await driver.get_elements(refresh=True)
        screen = _detect_screen(els)
        log("   [create] ecran: %s (step %d)" % (screen, step + 1))

        # ── Feed = succes ──
        if screen == "feed":
            stats["success"] = True
            log("   ✅ compte Threads cree!")
            break

        # ── Welcome — tap sur le username IG ──
        # Elements: "Rejoindre la plateforme...", "<username>",
        #           "Utiliser un numero de mobile", "Utiliser un autre profil"
        elif screen == "welcome":
            tapped = False

            # Cherche le username exact dans les elements
            for e in els:
                t = e.get("text", "").strip()
                if t.lower() == username.lower() and e.get("tap"):
                    await driver.ht.tap(e["tap"]["x"], e["tap"]["y"])
                    log("   -> %s" % t)
                    tapped = True
                    break

            # Fallback: tap sur le premier element qui n'est pas un texte connu
            if not tapped:
                skip = {"rejoindre la plateforme", "utiliser un numéro",
                        "utiliser un autre profil", "retour", ""}
                for e in els:
                    t = e.get("text", "").strip().lower()
                    if any(s in t for s in skip) or not t:
                        continue
                    if e.get("tap"):
                        await driver.ht.tap(e["tap"]["x"], e["tap"]["y"])
                        log("   -> %s (auto-detect)" % e.get("text", "?"))
                        tapped = True
                        break

            if not tapped:
                log("   ! aucun bouton username trouve")
                stats["error"] = "welcome_no_username"
                break

            await driver.wait('transition')
            await asyncio.sleep(3)

        # ── Privacy — "Suivant" (public pre-selectionne) ──
        elif screen == "privacy":
            # Public est deja selectionne par defaut, on tape juste "Suivant"
            if await driver.tap_element(contains="Suivant", refresh=False):
                log("   -> Suivant (profil public)")
            else:
                log("   ! bouton Suivant non trouve")
            await driver.wait('transition')
            await asyncio.sleep(3)

        # ── Confirm & join — chargement 10-15s ──
        elif screen == "confirm":
            # Le bouton "Confirmer et rejoindre Threads" est en bas (y > 650)
            confirm_btn = None
            for e in els:
                if "confirmer et rejoindre" in e.get("text", "").lower():
                    if e.get("tap", {}).get("y", 0) > 650:
                        confirm_btn = e
                        break

            if not confirm_btn:
                # Fallback: prend celui avec le y le plus grand
                matches = [e for e in els
                           if "confirmer et rejoindre" in e.get("text", "").lower()
                           and e.get("tap")]
                if matches:
                    confirm_btn = max(matches, key=lambda e: e["tap"].get("y", 0))

            if confirm_btn:
                await driver.ht.tap(confirm_btn["tap"]["x"], confirm_btn["tap"]["y"])
                log("   -> Confirmer et rejoindre Threads")
            else:
                log("   ! bouton confirmer non trouve")

            # Chargement long (10-15s typiquement)
            await driver.wait('transition')
            await asyncio.sleep(15)

        # ── Follow suggestions — "Ignorer" ──
        elif screen == "suggestions":
            if await driver.tap_element(contains="Ignorer", refresh=False):
                log("   -> Ignorer (suggestions)")
            else:
                log("   ! bouton Ignorer non trouve")
            await driver.wait('transition')
            await asyncio.sleep(3)

        # ── Popups optionnels ──
        elif screen == "notif_popup":
            if await driver.tap_element(contains="Plus tard", refresh=False):
                log("   -> Plus tard (notifications)")
            await driver.wait('transition')
            await asyncio.sleep(2)

        elif screen == "save_login":
            if await driver.tap_element(contains="Plus tard", refresh=False):
                log("   -> Plus tard (save login)")
            elif await driver.tap_element(contains="Enregistrer", refresh=False):
                log("   -> Enregistrer")
            await driver.wait('transition')
            await asyncio.sleep(2)

        # ── Erreurs ──
        elif screen == "checkpoint":
            log("   ⚠️  CHECKPOINT detecte")
            stats["checkpoint"] = True
            stats["error"] = "checkpoint"
            break

        elif screen == "login_error":
            log("   ❌ erreur de login")
            stats["error"] = "login_error"
            break

        # ── Ecran inconnu ──
        elif screen == "unknown":
            log("   ? ecran inconnu, attente...")
            await asyncio.sleep(3)

            # Retry detection
            els2 = await driver.get_elements(refresh=True)
            screen2 = _detect_screen(els2)
            log("   [create] retry: %s" % screen2)

            if screen2 == "unknown":
                # Tente de fermer un popup generique
                for e in els2:
                    t = e.get("text", "").lower().strip()
                    y = e.get("tap", {}).get("y", 0)
                    if t in ["ok", "plus tard", "ne pas autoriser",
                             "autoriser", "ignorer"] and y > 400:
                        await driver.ht.tap(e["tap"]["x"], e["tap"]["y"])
                        log("   popup fermee: %s" % t)
                        await asyncio.sleep(2)
                        break
                else:
                    # Troisieme tentative
                    els3 = await driver.get_elements(refresh=True)
                    screen3 = _detect_screen(els3)
                    if screen3 == "unknown":
                        log("   !! ecran toujours inconnu, abort")
                        stats["error"] = "stuck_on_unknown"
                        break

    stats["duration_s"] = round(time.time() - start)
    return stats
