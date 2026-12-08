"""
ig_iphone/interact/account_create.py — Création de compte Instagram (async).

Crée un compte IG from scratch via UI automation sur iPhone.
Flow: onboarding → email/phone → code verif → username → password → birthday →
      GDPR → notifications → suggestions → feed

Usage:
    from ..interact.account_create import create_ig_account
    stats = await create_ig_account(
        driver, navigator,
        username="lea.newfit",
        password="MotDePasse123!",
        phone="+33612345678",
        sms_order_id="abc123",
        sms_provider=sms,
        birthday="2001-05-15",
        log=print,
    )
"""

import asyncio
import random
import re
import time
from datetime import datetime
from typing import Callable


# ── Screen detection ─────────────────────────────────────────────────────────

def _detect_ig_signup_screen(elements: list[dict]) -> str:
    """Detect current screen in the IG signup flow."""
    all_text = " ".join(
        (e.get("text") or "").lower() for e in elements
    )

    # Already logged in / on feed
    if "fil principal" in all_text or "main feed" in all_text:
        return "feed"
    if "explorer" in all_text and "reels" in all_text:
        return "feed"

    # Onboarding / welcome (first screen when app opens fresh)
    if "rejoignez instagram" in all_text or "join instagram" in all_text:
        return "onboarding"
    if "créer un compte" in all_text or "create new account" in all_text:
        return "onboarding"

    # Phone/email entry
    if ("numéro de mobile" in all_text or "mobile number" in all_text
            or "numéro de téléphone" in all_text or "phone number" in all_text):
        if "code de confirmation" not in all_text and "confirmation code" not in all_text:
            return "phone_entry"

    # Email entry
    if ("adresse e-mail" in all_text or "email address" in all_text):
        if "code de confirmation" not in all_text:
            return "email_entry"

    # Verification code
    if ("code de confirmation" in all_text or "confirmation code" in all_text
            or "entrez le code" in all_text or "enter the code" in all_text
            or "code à 6 chiffres" in all_text):
        return "verification_code"

    # Username choice
    if ("nom d'utilisateur" in all_text or "username" in all_text):
        if "mot de passe" not in all_text and "password" not in all_text:
            if ("créer un nom" in all_text or "create a username" in all_text
                    or "choisissez un nom" in all_text):
                return "username_choice"

    # Password
    if ("créer un mot de passe" in all_text or "create a password" in all_text
            or ("mot de passe" in all_text and "créer" in all_text)):
        return "password_entry"

    # Birthday
    if ("date de naissance" in all_text or "birthday" in all_text
            or "quel âge avez-vous" in all_text or "how old are you" in all_text
            or "anniversaire" in all_text):
        return "birthday"

    # Save login info
    if ("enregistrer" in all_text and "informations" in all_text
            or "save your login" in all_text or "enregistrer vos" in all_text):
        return "save_login"

    # GDPR / Conditions
    if ("conditions d'utilisation" in all_text or "terms of use" in all_text
            or "politique de confidentialité" in all_text or "j'accepte" in all_text
            or "i agree" in all_text):
        return "terms"

    # Profile photo
    if ("ajouter une photo de profil" in all_text or "add profile photo" in all_text
            or "photo de profil" in all_text):
        return "profile_photo"

    # Follow suggestions
    if ("suggestions" in all_text and "suiv" in all_text
            or "follow suggestions" in all_text
            or "personnes à suivre" in all_text
            or "people to follow" in all_text):
        return "follow_suggestions"

    # Notifications popup
    if ("activer les notifications" in all_text or "turn on notifications" in all_text
            or "veuillez activer" in all_text):
        return "notif_popup"

    # Challenge / checkpoint
    if ("suspect" in all_text or "challenge" in all_text
            or "confirmer votre identité" in all_text
            or "vérifier" in all_text and "identité" in all_text):
        return "checkpoint"

    # Login screen (should not be here during creation)
    if "se connecter" in all_text and "mot de passe" in all_text:
        return "login"

    # Phone/email choice before entering
    if ("téléphone" in all_text and "e-mail" in all_text
            and "inscri" in all_text):
        return "signup_method_choice"

    # Already have account prompt
    if "j'ai déjà un" in all_text or "already have" in all_text:
        return "onboarding"

    return "unknown"


async def _detect_screen(driver, log) -> str:
    """Detect current screen with fresh elements."""
    els = await driver.refresh_elements()
    return _detect_ig_signup_screen(els)


# ── Date picker helpers ──────────────────────────────────────────────────────

async def _set_birthday_picker(driver, day: int, month: int, year: int, log):
    """Set date in iOS UIDatePicker via swipe gestures on the picker wheels.

    iOS signup date picker has 3 columns: Month | Day | Year
    We use MCP adjust_date_picker if available, otherwise swipe.
    """
    from app.services.dispatch import mcp_call

    mcp_port = driver.ht.mcp_port if hasattr(driver.ht, "mcp_port") else 8190

    # French month names
    months_fr = [
        "", "janvier", "février", "mars", "avril", "mai", "juin",
        "juillet", "août", "septembre", "octobre", "novembre", "décembre",
    ]

    # Try MCP adjust_date_picker first (iOS native)
    month_name = months_fr[month] if month <= 12 else str(month)

    # Set day
    try:
        r = await mcp_call(
            mcp_port, "adjust_date_picker",
            {"column": 1, "value": str(day)},
            timeout=8,
        )
        log(f"   [birthday] jour → {day}")
    except Exception:
        pass

    await asyncio.sleep(0.5)

    # Set month
    try:
        r = await mcp_call(
            mcp_port, "adjust_date_picker",
            {"column": 0, "value": month_name},
            timeout=8,
        )
        log(f"   [birthday] mois → {month_name}")
    except Exception:
        pass

    await asyncio.sleep(0.5)

    # Set year
    try:
        r = await mcp_call(
            mcp_port, "adjust_date_picker",
            {"column": 2, "value": str(year)},
            timeout=8,
        )
        log(f"   [birthday] année → {year}")
    except Exception:
        pass

    await asyncio.sleep(0.5)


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
    birthday: str | None = None,  # "YYYY-MM-DD"
    full_name: str | None = None,
    log: Callable = print,
) -> dict:
    """Create a new Instagram account via UI automation.

    Args:
        driver: IGDriver instance
        navigator: IGNavigator instance
        username: Desired username
        password: Account password (min 6 chars)
        phone: Phone number with country code (e.g., "+33612345678")
        email: Email address (alternative to phone)
        sms_order_id: SMS provider order ID for code retrieval
        sms_provider: SMSProvider instance for getting verification code
        birthday: Date of birth in YYYY-MM-DD format (default: random 18-28 y/o)
        full_name: Display name (optional)
        log: Logging callable

    Returns:
        dict with: success, error, checkpoint, duration_s, needs_sms_code
    """
    start = time.time()
    stats = {
        "success": False,
        "checkpoint": False,
        "needs_sms_code": False,
        "needs_email_code": False,
        "error": None,
        "username": username,
        "phone": phone,
        "duration_s": 0,
    }

    log(f"-> Création compte IG @{username}")

    # Parse birthday
    if birthday:
        try:
            bd = datetime.strptime(birthday, "%Y-%m-%d")
            bd_day, bd_month, bd_year = bd.day, bd.month, bd.year
        except ValueError:
            bd_day, bd_month, bd_year = _random_birthday()
    else:
        bd_day, bd_month, bd_year = _random_birthday()

    # Launch Instagram
    await driver.ht.launch_app("com.burbn.instagram")
    await asyncio.sleep(5)

    max_steps = 25
    for step in range(max_steps):
        screen = await _detect_screen(driver, log)
        log(f"   [create] écran: {screen} (step {step + 1})")

        # ── Success: on feed ──
        if screen == "feed":
            stats["success"] = True
            log("   ✅ compte IG créé!")
            break

        # ── Onboarding: tap "Créer un compte" / sign up ──
        elif screen == "onboarding":
            # Try French then English
            tapped = await driver.tap_element(
                "Créer un compte", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Create new account", contains=True, refresh=True
                )
            if not tapped:
                # Sometimes it's just "S'inscrire" / "Sign Up"
                tapped = await driver.tap_element(
                    "inscrire", contains=True, refresh=True
                )
            if tapped:
                log("   -> Créer un compte")
            await asyncio.sleep(3)

        # ── Method choice: phone or email ──
        elif screen == "signup_method_choice":
            if phone:
                tapped = await driver.tap_element(
                    "Téléphone", contains=True, refresh=True
                )
                if not tapped:
                    tapped = await driver.tap_element(
                        "Phone", contains=True, refresh=True
                    )
                log("   -> Inscription par téléphone")
            else:
                tapped = await driver.tap_element(
                    "E-mail", contains=True, refresh=True
                )
                if not tapped:
                    tapped = await driver.tap_element(
                        "Email", contains=True, refresh=True
                    )
                log("   -> Inscription par e-mail")
            await asyncio.sleep(2)

        # ── Phone entry ──
        elif screen == "phone_entry":
            if not phone:
                log("   ⚠️ écran téléphone mais pas de numéro fourni")
                # Switch to email
                tapped = await driver.tap_element(
                    "E-mail", contains=True, refresh=True
                )
                if tapped:
                    log("   -> Bascule vers e-mail")
                await asyncio.sleep(2)
                continue

            # Tap phone field and type number
            els = await driver.refresh_elements()
            phone_field = None
            for e in els:
                t = (e.get("text") or "").lower()
                if "numéro" in t or "phone" in t or "mobile" in t:
                    if e.get("tap", {}).get("y", 0) > 200:
                        phone_field = e
                        break

            if phone_field and phone_field.get("tap"):
                await driver.ht.tap(
                    phone_field["tap"]["x"], phone_field["tap"]["y"]
                )
                await asyncio.sleep(0.5)

            # Type phone number (strip country code, IG adds it)
            phone_local = phone
            if phone.startswith("+33"):
                phone_local = "0" + phone[3:]
            elif phone.startswith("+"):
                phone_local = phone[1:]  # Keep digits after +

            log(f"   saisie numéro: {phone_local[:4]}****")
            await driver.type_text(phone_local)
            await asyncio.sleep(1)

            # Tap "Suivant" / "Next"
            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
            log("   -> Suivant")
            await asyncio.sleep(5)

        # ── Email entry ──
        elif screen == "email_entry":
            if not email:
                log("   ⚠️ écran email mais pas d'email fourni")
                # Switch to phone
                tapped = await driver.tap_element(
                    "Téléphone", contains=True, refresh=True
                )
                if tapped:
                    log("   -> Bascule vers téléphone")
                await asyncio.sleep(2)
                continue

            # Tap email field and type
            els = await driver.refresh_elements()
            email_field = None
            for e in els:
                t = (e.get("text") or "").lower()
                if "e-mail" in t or "email" in t or "adresse" in t:
                    if e.get("tap", {}).get("y", 0) > 200:
                        email_field = e
                        break

            if email_field and email_field.get("tap"):
                await driver.ht.tap(
                    email_field["tap"]["x"], email_field["tap"]["y"]
                )
                await asyncio.sleep(0.5)

            log(f"   saisie email: {email[:4]}****")
            await driver.type_text(email)
            await asyncio.sleep(1)

            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
            log("   -> Suivant")
            await asyncio.sleep(5)

        # ── Verification code ──
        elif screen == "verification_code":
            code = None

            # Try getting code from SMS provider
            if sms_provider and sms_order_id:
                log("   ⏳ attente du code SMS...")
                code = await sms_provider.wait_for_code(
                    sms_order_id, timeout=90, poll_interval=4
                )

            if not code:
                log("   ⚠️ pas de code SMS reçu")
                stats["needs_sms_code"] = True
                stats["error"] = "no_sms_code"
                break

            # Type the code
            els = await driver.refresh_elements()
            code_field = None
            for e in els:
                t = (e.get("text") or "").lower()
                if ("code" in t or "confirm" in t) and e.get("tap", {}).get("y", 0) > 200:
                    code_field = e
                    break

            if code_field and code_field.get("tap"):
                await driver.ht.tap(
                    code_field["tap"]["x"], code_field["tap"]["y"]
                )
                await asyncio.sleep(0.5)

            log(f"   saisie code: {code}")
            await driver.type_text(str(code))
            await asyncio.sleep(1)

            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
                if not tapped:
                    tapped = await driver.tap_element(
                        "Confirmer", contains=True, refresh=True
                    )
            log("   -> Suivant (code)")
            await asyncio.sleep(5)

        # ── Full name (sometimes shown) ──
        elif screen == "full_name_entry":
            name = full_name or _generate_full_name(username)
            els = await driver.refresh_elements()
            for e in els:
                t = (e.get("text") or "").lower()
                if ("nom" in t or "name" in t) and e.get("tap", {}).get("y", 0) > 200:
                    await driver.ht.tap(e["tap"]["x"], e["tap"]["y"])
                    await asyncio.sleep(0.5)
                    break

            log(f"   saisie nom: {name}")
            await driver.type_text(name)
            await asyncio.sleep(1)

            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
            await asyncio.sleep(3)

        # ── Username choice ──
        elif screen == "username_choice":
            # Clear any pre-filled username
            els = await driver.refresh_elements()
            user_field = None
            for e in els:
                t = (e.get("text") or "").lower()
                if ("nom d'utilisateur" in t or "username" in t) and e.get("tap", {}).get("y", 0) > 200:
                    user_field = e
                    break

            if user_field and user_field.get("tap"):
                await driver.ht.tap(
                    user_field["tap"]["x"], user_field["tap"]["y"]
                )
                await asyncio.sleep(0.5)
                # Triple tap to select all, then type new username
                await driver.ht.tap(
                    user_field["tap"]["x"], user_field["tap"]["y"]
                )
                await asyncio.sleep(0.1)
                await driver.ht.tap(
                    user_field["tap"]["x"], user_field["tap"]["y"]
                )
                await asyncio.sleep(0.3)

            # Clear field via select all + delete (MCP)
            from app.services.dispatch import mcp_call
            mcp_port = driver.ht.mcp_port if hasattr(driver.ht, "mcp_port") else 8190
            await mcp_call(mcp_port, "press_key", {"key": "select_all"}, timeout=5)
            await asyncio.sleep(0.3)
            await mcp_call(mcp_port, "press_key", {"key": "delete"}, timeout=5)
            await asyncio.sleep(0.3)

            log(f"   saisie username: @{username}")
            await driver.type_text(username)
            await asyncio.sleep(2)

            # Check if username is available (green check / error message)
            els = await driver.refresh_elements()
            all_text = " ".join((e.get("text") or "").lower() for e in els)
            if "n'est pas disponible" in all_text or "isn't available" in all_text:
                log(f"   ⚠️ @{username} pas disponible")
                # Try adding numbers
                for suffix in ["_", "00", str(random.randint(10, 99))]:
                    alt = username + suffix
                    await mcp_call(mcp_port, "press_key", {"key": "select_all"}, timeout=5)
                    await asyncio.sleep(0.2)
                    await mcp_call(mcp_port, "press_key", {"key": "delete"}, timeout=5)
                    await asyncio.sleep(0.2)
                    await driver.type_text(alt)
                    await asyncio.sleep(2)
                    els = await driver.refresh_elements()
                    all_text = " ".join((e.get("text") or "").lower() for e in els)
                    if "n'est pas disponible" not in all_text and "isn't available" not in all_text:
                        username = alt
                        stats["username"] = alt
                        log(f"   → username alternatif: @{alt}")
                        break

            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
            log("   -> Suivant (username)")
            await asyncio.sleep(3)

        # ── Password entry ──
        elif screen == "password_entry":
            els = await driver.refresh_elements()
            pw_field = None
            for e in els:
                t = (e.get("text") or "").lower()
                if "mot de passe" in t or "password" in t:
                    if e.get("tap", {}).get("y", 0) > 200:
                        pw_field = e
                        break

            if pw_field and pw_field.get("tap"):
                await driver.ht.tap(
                    pw_field["tap"]["x"], pw_field["tap"]["y"]
                )
                await asyncio.sleep(0.5)

            log(f"   saisie mot de passe ({len(password)} chars)")
            await driver.type_text(password)
            await asyncio.sleep(1)

            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
            log("   -> Suivant (password)")
            await asyncio.sleep(3)

        # ── Birthday ──
        elif screen == "birthday":
            log(f"   date de naissance: {bd_day:02d}/{bd_month:02d}/{bd_year}")
            await _set_birthday_picker(driver, bd_day, bd_month, bd_year, log)
            await asyncio.sleep(1)

            tapped = await driver.tap_element(
                "Suivant", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Next", contains=True, refresh=True
                )
            log("   -> Suivant (birthday)")
            await asyncio.sleep(3)

        # ── Terms / GDPR ──
        elif screen == "terms":
            tapped = await driver.tap_element(
                "J'accepte", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "I agree", contains=True, refresh=True
                )
            if not tapped:
                tapped = await driver.tap_element(
                    "Suivant", contains=True, refresh=True
                )
            log("   -> J'accepte les conditions")
            await asyncio.sleep(3)

        # ── Save login ──
        elif screen == "save_login":
            tapped = await driver.tap_element(
                "Enregistrer", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Save", contains=True, refresh=True
                )
            if not tapped:
                tapped = await driver.tap_element(
                    "Plus tard", contains=True, refresh=True
                )
            log("   -> Enregistrer login")
            await asyncio.sleep(2)

        # ── Profile photo ──
        elif screen == "profile_photo":
            # Skip photo for now
            tapped = await driver.tap_element(
                "Passer", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Skip", contains=True, refresh=True
                )
            if not tapped:
                tapped = await driver.tap_element(
                    "Ignorer", contains=True, refresh=True
                )
            log("   -> Passer la photo de profil")
            await asyncio.sleep(2)

        # ── Follow suggestions ──
        elif screen == "follow_suggestions":
            tapped = await driver.tap_element(
                "Passer", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Skip", contains=True, refresh=True
                )
            if not tapped:
                tapped = await driver.tap_element(
                    "Ignorer", contains=True, refresh=True
                )
            if not tapped:
                tapped = await driver.tap_element(
                    "Suivant", contains=True, refresh=True
                )
            log("   -> Ignorer les suggestions")
            await asyncio.sleep(3)

        # ── Notifications popup ──
        elif screen == "notif_popup":
            tapped = await driver.tap_element(
                "Plus tard", contains=True, refresh=True
            )
            if not tapped:
                tapped = await driver.tap_element(
                    "Ne pas autoriser", contains=True, refresh=True
                )
            if not tapped:
                tapped = await driver.tap_element(
                    "Not Now", contains=True, refresh=True
                )
            log("   -> Plus tard (notifications)")
            await asyncio.sleep(2)

        # ── Checkpoint ──
        elif screen == "checkpoint":
            log("   ⚠️ CHECKPOINT détecté")
            stats["checkpoint"] = True
            stats["error"] = "checkpoint"
            break

        # ── Login screen (shouldn't be here) ──
        elif screen == "login":
            log("   ⚠️ sur l'écran de login au lieu de création")
            stats["error"] = "wrong_screen_login"
            break

        # ── Unknown ──
        elif screen == "unknown":
            log("   ? écran inconnu, tentative recovery...")
            await asyncio.sleep(3)

            # Try common dismiss buttons
            for label in ["OK", "Plus tard", "Passer", "Suivant",
                          "Ignorer", "Ne pas autoriser", "Fermer"]:
                tapped = await driver.tap_element(
                    label, contains=True, refresh=(label == "OK")
                )
                if tapped:
                    log(f"   popup: {label}")
                    await asyncio.sleep(2)
                    break
            else:
                # Second unknown in a row → dump and move on
                screen2 = await _detect_screen(driver, log)
                if screen2 == "unknown":
                    els = await driver.refresh_elements()
                    visible = [
                        (e.get("text") or "")[:60]
                        for e in els if e.get("text")
                    ]
                    log(f"   [dump] {visible[:10]}")
                    # Try tapping any "Suivant" or "Next" button
                    for btn in ["Suivant", "Next", "Continuer", "Continue"]:
                        if await driver.tap_element(btn, refresh=False):
                            log(f"   -> fallback {btn}")
                            await asyncio.sleep(3)
                            break
                    else:
                        if step >= max_steps - 2:
                            log("   !! abandon après écrans inconnus")
                            stats["error"] = "unknown_screen"
                            break

    stats["duration_s"] = round(time.time() - start)
    log(f"   [create] terminé en {stats['duration_s']}s — {'✅' if stats['success'] else '❌'}")
    return stats


# ── Helpers ──────────────────────────────────────────────────────────────────

def _random_birthday() -> tuple[int, int, int]:
    """Generate a random birthday for someone aged 18-28."""
    import random
    from datetime import datetime, timedelta

    now = datetime.now()
    age = random.randint(18, 28)
    birth_year = now.year - age
    birth_month = random.randint(1, 12)
    birth_day = random.randint(1, 28)  # safe for all months
    return birth_day, birth_month, birth_year


def _generate_full_name(username: str) -> str:
    """Generate a plausible display name from username."""
    # Split by dots, underscores
    parts = re.split(r"[._]", username)
    # Capitalize each part
    name = " ".join(p.capitalize() for p in parts if len(p) > 1)
    return name[:30] if name else username.capitalize()[:30]
