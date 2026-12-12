"""
ig_iphone/interact/account_create.py — Création de compte Instagram (async).

Crée un compte IG from scratch via UI automation sur iPhone.
Flow (17 écrans):
  1. Accueil         → tap "Démarrer"
  2. Numéro/email    → saisie + "Suivant"
  3. Code confirm    → saisie 6 chiffres + "Suivant"
  4. Mot de passe    → saisie + "Suivant"
  5. Date naissance  → picker glissant + "Suivant"
  6. Nom complet     → saisie + "Suivant"
  7. Username        → saisie + "Suivant" (retry si pris)
  8. Conditions      → "J'accepte"
  9. Photo profil    → "Ignorer"
 10. Contacts        → "Ignorer"
 11. Perso profil    → "Ignorer"
 12. Ajout tel/mail  → "Ignorer"
 13. Follow 5        → "Suivant"
 14. Notifications   → "Ignorer"
 15. Intérêts        → "Ignorer"
 16. Cookies         → "Autoriser tous les cookies"
 17. Feed            → ✅ succès

Usage:
    from ..interact.account_create import create_ig_account
"""

import asyncio
import random
import re
import time
from typing import Callable


# ── Screen detection based on real dumps ─────────────────────────────────────

def _detect_screen(elements: list[dict]) -> str:
    """Detect current screen from MCP accessibility tree elements."""
    texts = []
    for e in elements:
        t = (e.get("text") or "").strip()
        if t:
            texts.append(t.lower())
    all_text = " ".join(texts)

    # 17. Feed (success)
    if "fil principal" in all_text and "barre des stories" in all_text:
        return "feed"
    if "fil principal d'instagram" in all_text or "fil principal d’instagram" in all_text:
        return "feed"

    # 1. Welcome / Accueil
    if "rejoignez instagram" in all_text and "démarrer" in all_text:
        return "welcome"

    # 2. Phone number entry — match on TITLE only ("Quel est votre numéro de mobile ?")
    # The phone screen also has "adresse e-mail" in its toggle button, so we
    # can't use "adresse e-mail" to distinguish — must use the page titles.
    if "quel est votre numéro de mobile" in all_text:
        if "code de confirmation" not in all_text:
            return "phone_entry"

    # 2b. Email entry — match on TITLE only ("Quelle est votre adresse e-mail ?")
    if "quelle est votre adresse e-mail" in all_text:
        if "code de confirmation" not in all_text:
            return "email_entry"

    # 3. Confirmation code
    if "entrez le code de confirmation" in all_text or "champ de saisie du code" in all_text:
        return "confirmation_code"

    # 4. Password
    if "créez un mot de passe" in all_text:
        return "password"

    # 5. Birthday
    if "quelle est votre date de naissance" in all_text:
        return "birthday"

    # 6. Full name
    if "comment vous appelez-vous" in all_text and "nom complet" in all_text:
        return "full_name"

    # 7. Username
    if "créez un nom de profil" in all_text:
        # Check if username is valid or not
        if "n'est pas valide" in all_text or "n’est pas valide" in all_text:
            return "username_invalid"
        return "username"

    # 8. Terms & conditions
    if "acceptez les conditions" in all_text or "j'accepte" in all_text or "j’accepte" in all_text:
        if "conditions générales" in all_text or "politique de confidentialité" in all_text:
            return "terms"

    # 9. Profile photo
    if "ajoutez une photo de profil" in all_text:
        return "profile_photo"

    # 10. Sync contacts
    if "trouvez des ami" in all_text and "synchronis" in all_text:
        return "sync_contacts"

    # 11. Profile customization
    if "créez un profil qui reflète" in all_text or "créez un profil qui refl" in all_text:
        return "customize_profile"

    # 12. Add phone/email (secondary)
    if "ajoutez un numéro de mobile" in all_text or "ajoutez une adresse e-mail" in all_text:
        return "add_contact"

    # 13. Follow 5 people
    if "suivez 5" in all_text or ("suivez" in all_text and "personnes" in all_text):
        return "follow_suggestions"

    # 14. Notifications
    if "activez les notifications" in all_text:
        return "notifications"

    # 15. Interests
    if "choisissez ce que vous voulez voir" in all_text:
        return "interests"

    # 16. Cookies
    if "autoriser l'utilisation des cookies" in all_text or "autoriser l’utilisation des cookies" in all_text:
        return "cookies"
    if "cookies" in all_text and ("autoriser tous" in all_text or "refuser les cookies" in all_text):
        return "cookies"

    # Loading / intermediate
    if "chargement" in all_text:
        return "loading"

    # Checkpoint
    if "suspect" in all_text or "confirmer votre identité" in all_text:
        return "checkpoint"

    return "unknown"


async def _get_screen(driver, log) -> str:
    """Detect current screen with fresh elements."""
    els = await driver.refresh_elements()
    screen = _detect_screen(els)
    return screen


# ── Date picker via swipe ────────────────────────────────────────────────────

async def _set_birthday(driver, day: int, month: int, year: int, log):
    """Set date in iOS picker via swipe gestures on the 3 columns.

    Columns from dump: Jour (x≈80), Mois (x≈175), Année (x≈284), all at y≈625.
    Swipe UP = increases value (next day/month).
    Swipe DOWN = decreases value (for year: go to past = what we want).

    Strategy:
    - Day: swipe up N times where N = target_day - 9 (default is ~today's date)
      Actually, since it loops, just swipe to reach target.
    - Month: same, swipe to reach target month.
    - Year: swipe DOWN to go to past (target ~2000-2006).
    """
    await driver.ht._ensure_screen()
    sw = driver.ht.screen_w
    sh = driver.ht.screen_h

    # Column X positions (from dump, screen width ~375)
    day_x = 80
    month_x = 175
    year_x = 284
    picker_y = 625  # center Y of picker

    # Number of swipes needed for year (from 2026 to target, ~20-26 swipes)
    current_year = 2026
    year_diff = current_year - year  # e.g., 2026 - 2002 = 24

    # Swipe year DOWN (to go to past) — each swipe moves ~2 years on iOS picker
    year_swipes = max(1, year_diff // 2)
    log(f"   [birthday] année {current_year} → {year} ({year_swipes} swipes down)")
    for i in range(year_swipes):
        await driver.ht.swipe(
            year_x, picker_y - 20,
            year_x, picker_y + 40,
            duration=random.randint(200, 350),
        )
        await asyncio.sleep(0.15)
        if i % 5 == 4:
            await asyncio.sleep(0.3)

    await asyncio.sleep(0.5)

    # Swipe month — from current month to target
    # Swipe UP to increase month number
    import datetime
    current_month = datetime.datetime.now().month
    month_diff = month - current_month
    if month_diff < 0:
        month_diff += 12  # loop around
    month_swipes = max(1, month_diff // 2) if month_diff > 0 else 0
    if month_swipes > 0:
        log(f"   [birthday] mois → {month} ({month_swipes} swipes up)")
        for i in range(month_swipes):
            await driver.ht.swipe(
                month_x, picker_y + 20,
                month_x, picker_y - 40,
                duration=random.randint(200, 350),
            )
            await asyncio.sleep(0.15)

    await asyncio.sleep(0.5)

    # Swipe day — from current day to target
    current_day = datetime.datetime.now().day
    day_diff = day - current_day
    if day_diff < 0:
        day_diff += 31  # loop around
    day_swipes = max(1, day_diff // 2) if (day_diff > 0 and day_diff < 28) else 0
    if day_swipes > 0:
        log(f"   [birthday] jour → {day} ({day_swipes} swipes up)")
        for i in range(day_swipes):
            await driver.ht.swipe(
                day_x, picker_y + 20,
                day_x, picker_y - 40,
                duration=random.randint(200, 350),
            )
            await asyncio.sleep(0.15)

    await asyncio.sleep(0.5)
    log(f"   [birthday] → {day:02d}/{month:02d}/{year}")


# ── Main creation function ───────────────────────────────────────────────────

async def create_ig_account(
    driver,
    navigator,
    *,
    username: str,
    password: str,
    phone: str | None = None,
    email: str | None = None,
    sms_order_id: str | None = None,
    sms_provider=None,
    birthday: str | None = None,
    full_name: str | None = None,
    channel: str = "sms",
    sms_country: str | None = None,
    sms_max_price: float | None = None,
    log: Callable = print,
) -> dict:
    """Create a new Instagram account via UI automation on iPhone.

    Returns dict with: success, error, checkpoint, duration_s, username
    """
    start = time.time()
    stats = {
        "success": False,
        "checkpoint": False,
        "error": None,
        "username": username,
        "phone": phone,
        "duration_s": 0,
    }

    # Parse birthday
    if birthday:
        try:
            from datetime import datetime
            bd = datetime.strptime(birthday, "%Y-%m-%d")
            bd_day, bd_month, bd_year = bd.day, bd.month, bd.year
        except ValueError:
            bd_day, bd_month, bd_year = _random_birthday()
    else:
        bd_day, bd_month, bd_year = _random_birthday()

    # Generate full name if not provided
    if not full_name:
        full_name = _generate_full_name(username)

    log(f"-> Création compte IG @{username}")

    # Launch Instagram
    await driver.ht.launch_app("com.burbn.instagram")
    await asyncio.sleep(5)

    max_steps = 30  # extra room for SMS retries (back → phone → code per retry)
    username_attempts = 0
    sms_retry_count = 0
    max_sms_retries = 2  # up to 2 retries = 3 total attempts
    last_screen = None
    same_screen_count = 0

    for step in range(max_steps):
        screen = await _get_screen(driver, log)
        log(f"   [{step+1}/{max_steps}] écran: {screen}")

        # Stuck detection: 5 consecutive times on the same screen → abort
        if screen == last_screen:
            same_screen_count += 1
            if same_screen_count >= 5:
                log(f"   ❌ bloqué sur '{screen}' depuis {same_screen_count} itérations, abandon")
                stats["error"] = f"stuck_on_{screen}"
                break
        else:
            same_screen_count = 1
            last_screen = screen

        # ── 17. Feed = SUCCESS ──
        if screen == "feed":
            stats["success"] = True
            log("   ✅ compte IG @%s créé!" % stats["username"])
            break

        # ── 1. Welcome ──
        elif screen == "welcome":
            # Tap "Démarrer" (element 2, coords ~188,648)
            tapped = await driver.tap_element("Démarrer", contains=True, refresh=True)
            if not tapped:
                tapped = await driver.tap_element("marrer", contains=True, refresh=False)
            log("   → Démarrer" if tapped else "   ! Démarrer non trouvé")
            await asyncio.sleep(3)

        # ── 2. Phone entry ──
        elif screen == "phone_entry":
            if not phone:
                # Switch to email
                tapped = await driver.tap_element(
                    "inscrire avec une adresse e-mail", contains=True, refresh=True
                )
                log("   → Bascule vers e-mail")
                await asyncio.sleep(2)
                continue

            # Tap phone field — exact match to avoid hitting the title
            # Title: "Quel est votre numéro de mobile ?" vs field: "Numéro de mobile"
            field = await driver.find_element("Numéro de mobile", contains=False, refresh=True)
            if not field:
                # Fallback: pick the lowest element matching "mobile"
                all_matches = await driver.find_elements("mobile", contains=True)
                if len(all_matches) > 1:
                    field = max(all_matches, key=lambda e: e.get("tap", {}).get("y", 0))
                elif all_matches:
                    field = all_matches[0]

            if field and field.get("tap"):
                await driver.ht.tap(field["tap"]["x"], field["tap"]["y"])
                await asyncio.sleep(1.0)

                # Clear any residual text — tap the "Effacer le texte" button if present
                clear_btn = await driver.find_element("Effacer le texte", contains=True, refresh=True)
                if clear_btn and clear_btn.get("tap"):
                    await driver.ht.tap(clear_btn["tap"]["x"], clear_btn["tap"]["y"])
                    log("   🗑️ champ numéro effacé")
                    await asyncio.sleep(0.5)
                    # Re-tap the field to refocus after clearing
                    await driver.ht.tap(field["tap"]["x"], field["tap"]["y"])
                    await asyncio.sleep(0.5)

            # Strip country code — IG already has "+33" prefix for France
            phone_local = phone
            if phone.startswith("+33"):
                phone_local = phone[3:]  # Remove +33, IG already adds it
            elif phone.startswith("0"):
                phone_local = phone[1:]  # Remove leading 0

            log(f"   saisie numéro: {phone_local[:3]}****")
            await driver.type_text(phone_local)
            await asyncio.sleep(1.5)

            # Tap "Suivant"
            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant")
            await asyncio.sleep(5)

        # ── 2b. Email entry ──
        elif screen == "email_entry":
            if not email:
                # SMS channel but landed on email screen — switch to phone
                log("   → Bascule vers numéro")
                await driver.tap_element("numéro de mobile", contains=True, refresh=True)
                await asyncio.sleep(2)
                continue

            # Exact match "Adresse e-mail" — avoids matching the title
            # "Quelle est votre adresse e-mail ?" which contains=True would hit first.
            field = await driver.find_element("Adresse e-mail", contains=False, refresh=True)
            if not field:
                # Fallback: search all elements for the input field placeholder
                field = await driver.find_element("Adresse e-mail", contains=True, refresh=True)
                # If multiple matches, pick the one lowest on screen (the input, not the title)
                if field:
                    all_matches = await driver.find_elements("Adresse e-mail", contains=True)
                    if len(all_matches) > 1:
                        # Input field is lower on screen than the title
                        field = max(all_matches, key=lambda e: e.get("tap", {}).get("y", 0))

            if field and field.get("tap"):
                await driver.ht.tap(field["tap"]["x"], field["tap"]["y"])
                await asyncio.sleep(1.0)
                # Clear any residual text from a previous attempt
                await driver.ht._call("input_text", {"text": ""})
                await asyncio.sleep(0.3)

            log(f"   saisie email: {email[:5]}****")
            await driver.type_text(email)
            await asyncio.sleep(1.5)

            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant")
            await asyncio.sleep(5)

        # ── 3. Confirmation code ──
        elif screen == "confirmation_code":
            code = None

            if sms_provider and sms_order_id:
                if channel == "email":
                    log("   ⏳ attente code e-mail...")
                    code = await sms_provider.wait_for_email_code(
                        sms_order_id, timeout=120, poll_interval=5
                    )
                else:
                    log("   ⏳ attente code SMS...")
                    code = await sms_provider.wait_for_code(
                        sms_order_id, timeout=90, poll_interval=4
                    )

            if not code:
                if sms_retry_count < max_sms_retries and sms_provider and channel == "sms" and sms_country:
                    sms_retry_count += 1
                    log(f"   ⚠️ pas de code reçu — retry {sms_retry_count}/{max_sms_retries}")

                    # 1. Cancel old order
                    try:
                        await sms_provider.cancel(sms_order_id)
                        log(f"   🗑️ ancien numéro annulé")
                    except Exception:
                        pass

                    # 2. Buy new number (same country, same price tier)
                    try:
                        svc_map = {"ig": "instagram", "th": "instagram", "x": "twitter"}
                        service = svc_map.get("ig", "instagram")
                        new_order = await sms_provider.buy_number(
                            service, country=sms_country, max_price=sms_max_price,
                        )
                        phone = new_order["phone"]
                        sms_order_id = new_order["id"]
                        log(f"   📱 nouveau numéro: {phone[:6]}****")
                    except Exception as rebuy_err:
                        log(f"   ❌ impossible de racheter un numéro: {str(rebuy_err)[:80]}")
                        stats["error"] = "no_verification_code"
                        break

                    # 3. Tap "Retour" to go back to phone_entry
                    await driver.tap_element("Retour", contains=False, refresh=True)
                    log("   ← Retour vers saisie numéro")
                    await asyncio.sleep(3)
                    # Loop will re-enter on phone_entry and type the new number
                    continue
                else:
                    log("   ⚠️ pas de code reçu")
                    stats["error"] = "no_verification_code"
                    break

            # Tap code field (element 3, "Champ de saisie du code", ~188,246)
            field = await driver.find_element("Champ de saisie du code", contains=True, refresh=True)
            if field and field.get("tap"):
                await driver.ht.tap(field["tap"]["x"], field["tap"]["y"])
                await asyncio.sleep(0.5)

            log(f"   saisie code: {code}")
            await driver.type_text(str(code))
            await asyncio.sleep(1)

            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant (code)")
            await asyncio.sleep(5)

        # ── 4. Password ──
        elif screen == "password":
            # Password field is already focused when arriving on this screen,
            # so no need to tap on it. Just clear any residual text and type.
            await driver.ht._call("input_text", {"text": ""})
            await asyncio.sleep(0.3)

            log(f"   saisie mot de passe ({len(password)} chars)")
            await driver.type_text(password)
            await asyncio.sleep(1)

            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant (password)")
            await asyncio.sleep(4)

        # ── 5. Birthday ──
        elif screen == "birthday":
            await _set_birthday(driver, bd_day, bd_month, bd_year, log)

            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant (birthday)")
            await asyncio.sleep(4)

        # ── 6. Full name ──
        elif screen == "full_name":
            field = await driver.find_element("Nom complet", contains=True, refresh=True)
            if field and field.get("tap"):
                await driver.ht.tap(field["tap"]["x"], field["tap"]["y"])
                await asyncio.sleep(0.5)

            log(f"   saisie nom: {full_name}")
            await driver.type_text(full_name)
            await asyncio.sleep(1)

            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant (nom)")
            await asyncio.sleep(4)

        # ── 7. Username ──
        elif screen in ("username", "username_invalid"):
            if screen == "username_invalid":
                username_attempts += 1
                if username_attempts > 5:
                    log("   ❌ 5 usernames refusés, abandon")
                    stats["error"] = "all_usernames_taken"
                    break
                # Generate alternative username
                suffix = str(random.randint(10, 99))
                alt_username = username.rstrip("0123456789_") + suffix
                log(f"   ⚠️ @{username} pris → essai @{alt_username}")
                username = alt_username
                stats["username"] = alt_username

            # Clear and type username — exact match to avoid title
            field = await driver.find_element("Nom d'utilisateur", contains=False, refresh=True)
            if not field:
                field = await driver.find_element("Nom de profil", contains=False, refresh=True)
            if not field:
                # Fallback: lowest element matching "nom"
                all_matches = await driver.find_elements("nom", contains=True)
                if len(all_matches) > 1:
                    field = max(all_matches, key=lambda e: e.get("tap", {}).get("y", 0))
                elif all_matches:
                    field = all_matches[0]

            if field and field.get("tap"):
                # Tap the right side of the field to place cursor at end
                await driver.ht.tap(330, field["tap"]["y"])
                await asyncio.sleep(0.5)

            # OCR to read pre-filled username and count chars to delete
            try:
                ocr_result = await driver.ht._call("ocr_screen")
                if isinstance(ocr_result, str):
                    ocr_data = __import__("json").loads(ocr_result)
                else:
                    ocr_data = ocr_result
                field_y = field["tap"]["y"] if field and field.get("tap") else 252
                prefilled = ""
                for t in ocr_data.get("texts", []):
                    ty = t.get("tap", {}).get("y", 0)
                    if abs(ty - field_y) < 15 and t.get("text", "").strip() not in ("Nom de profil", ""):
                        prefilled = t["text"].strip().strip("|").strip()
                        break
                if prefilled:
                    # Tap supprimer key for each character to clear
                    delete_count = len(prefilled) + 5  # extra margin
                    log(f"   🗑️ suppression username pré-rempli ({len(prefilled)} chars)")
                    for _ in range(delete_count):
                        await driver.ht.tap(351, 659)
                        await asyncio.sleep(0.03)
                    await asyncio.sleep(0.3)
            except Exception as ocr_err:
                log(f"   ⚠️ OCR échoué: {str(ocr_err)[:50]}, fallback supprimer x30")
                for _ in range(30):
                    await driver.ht.tap(351, 659)
                    await asyncio.sleep(0.03)
                await asyncio.sleep(0.3)

            log(f"   saisie username: @{username}")
            await driver.type_text(username)
            await asyncio.sleep(2)  # Wait for validation check

            await driver.tap_element("Suivant", contains=True, refresh=True)
            log("   → Suivant (username)")
            await asyncio.sleep(4)

        # ── 8. Terms & conditions ──
        elif screen == "terms":
            # Exact match — "J'accepte" button only, not the description text
            # that also contains "J'accepte" ("En appuyant sur J'accepte, vous...")
            field = await driver.find_element("J'accepte", contains=False, refresh=True)
            if not field:
                # Fallback: pick the lowest element matching "accepte" (= the button)
                all_matches = await driver.find_elements("accepte", contains=True)
                if all_matches:
                    field = max(all_matches, key=lambda e: e.get("tap", {}).get("y", 0))
            if field and field.get("tap"):
                await driver.ht.tap(field["tap"]["x"], field["tap"]["y"])
            log("   → J'accepte")
            # Long wait — IG processes the account creation here
            await asyncio.sleep(8)

        # ── 9. Profile photo ──
        elif screen == "profile_photo":
            await driver.tap_element("Ignorer", contains=True, refresh=True)
            log("   → Ignorer (photo)")
            await asyncio.sleep(3)

        # ── 10. Sync contacts ──
        elif screen == "sync_contacts":
            tapped = await driver.tap_element("Ignorer", contains=True, refresh=True)
            if not tapped:
                # Sometimes button is at bottom, try "Suivant" with skip intent
                await driver.tap_element("Suivant", contains=True, refresh=False)
            log("   → Ignorer (contacts)")
            await asyncio.sleep(3)

        # ── 11. Customize profile ──
        elif screen == "customize_profile":
            await driver.tap_element("Ignorer", contains=True, refresh=True)
            log("   → Ignorer (profil)")
            await asyncio.sleep(3)

        # ── 12. Add phone/email (secondary) ──
        elif screen == "add_contact":
            tapped = await driver.tap_element("Ignorer", contains=True, refresh=True)
            if not tapped:
                await driver.tap_element("Suivant", contains=True, refresh=False)
            log("   → Ignorer (contact secondaire)")
            await asyncio.sleep(3)

        # ── 13. Follow 5 people ──
        elif screen == "follow_suggestions":
            # Optional: follow some people for warmth
            # For now just tap "Suivant"
            tapped = await driver.tap_element("Suivant", contains=True, refresh=True)
            if not tapped:
                tapped = await driver.tap_element("Ignorer", contains=True, refresh=False)
            log("   → Suivant (follow)")
            await asyncio.sleep(3)

        # ── 14. Notifications ──
        elif screen == "notifications":
            await driver.tap_element("Ignorer", contains=True, refresh=True)
            log("   → Ignorer (notifications)")
            await asyncio.sleep(2)

        # ── 15. Interests ──
        elif screen == "interests":
            tapped = await driver.tap_element("Ignorer", contains=True, refresh=True)
            if not tapped:
                tapped = await driver.tap_element("Terminé", contains=True, refresh=False)
            log("   → Ignorer (intérêts)")
            await asyncio.sleep(3)

        # ── 16. Cookies ──
        elif screen == "cookies":
            await driver.tap_element("Autoriser tous les cookies", contains=True, refresh=True)
            log("   → Autoriser cookies")
            await asyncio.sleep(3)

        # ── Loading ──
        elif screen == "loading":
            log("   ⏳ chargement...")
            await asyncio.sleep(3)

        # ── Checkpoint ──
        elif screen == "checkpoint":
            log("   ⚠️ CHECKPOINT détecté")
            stats["checkpoint"] = True
            stats["error"] = "checkpoint"
            break

        # ── Unknown ──
        elif screen == "unknown":
            log("   ? écran inconnu, attente...")
            await asyncio.sleep(3)

            # Try common dismiss buttons
            for label in ["Ignorer", "Suivant", "OK", "Plus tard",
                          "Fermer", "Terminé", "Ne pas autoriser"]:
                tapped = await driver.tap_element(
                    label, contains=True, refresh=(label == "Ignorer")
                )
                if tapped:
                    log(f"   → dismiss: {label}")
                    await asyncio.sleep(2)
                    break
            else:
                # Dump elements for debug
                els = driver.elements if hasattr(driver, 'elements') else []
                visible = [(e.get("text") or "")[:50] for e in els if e.get("text")]
                log(f"   [dump] {visible[:8]}")

                # If stuck for 2 unknowns in a row, try harder
                screen2 = await _get_screen(driver, log)
                if screen2 == "unknown" and step > max_steps - 3:
                    log("   !! abandon après écrans inconnus")
                    stats["error"] = "stuck_unknown_screen"
                    break

    stats["duration_s"] = round(time.time() - start)
    if not stats["success"] and not stats["error"]:
        stats["error"] = "max_steps_reached"

    log(f"   [create] terminé en {stats['duration_s']}s — {'✅' if stats['success'] else '❌ ' + (stats['error'] or '')}")
    return stats


# ── Helpers ──────────────────────────────────────────────────────────────────

def _random_birthday() -> tuple[int, int, int]:
    """Generate a random birthday for someone aged 18-28."""
    from datetime import datetime
    now = datetime.now()
    age = random.randint(18, 28)
    return random.randint(1, 28), random.randint(1, 12), now.year - age


def _generate_full_name(username: str) -> str:
    """Generate a plausible display name from username."""
    parts = re.split(r"[._]", username)
    name = " ".join(p.capitalize() for p in parts if len(p) > 1)
    return name[:30] if name else username.capitalize()[:30]
