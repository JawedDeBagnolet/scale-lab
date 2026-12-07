/*
 * frida_extract_bearer.js — Extract Threads bearer token from memory.
 *
 * Navigates the ObjC object graph:
 *   UIApplication → delegate → appCoordinator → userSession → authHeaderManager → authHeaders
 *
 * Also extracts: User-Agent, FamilyDeviceID, username, Threads pk
 *
 * Usage:
 *   frida -H <iphone_ip> -n Threads -l frida_extract_bearer.js -q
 *   frida -H 127.0.0.1 -n Threads -l frida_extract_bearer.js -q   (via tunnel)
 *
 * Output:
 *   - Prints BEARER_JSON:{...} to stdout (for shell capture)
 *   - Writes /tmp/th_bearer.json on iPhone
 *
 * Requirements:
 *   - frida-server running on iPhone (-l 0.0.0.0 for network access)
 *   - Threads app open and logged in
 *   - frida-tools on the machine running this script
 */

function extract() {
    try {
        var app = ObjC.classes.UIApplication.sharedApplication();
        var delegate = app.delegate();

        // ── 1. Find coordinator ──────────────────────────────────────
        var coordinator = null;
        var delegateIvars = ObjC.Object(delegate).$ivars;

        var coordNames = ['_appCoordinator', '_coordinator', '_mainCoordinator'];
        for (var i = 0; i < coordNames.length; i++) {
            try {
                coordinator = delegate.valueForKey_(coordNames[i]);
                if (coordinator && !coordinator.isNull()) break;
                coordinator = null;
            } catch(e) {}
        }

        if (!coordinator) {
            var keys = Object.keys(delegateIvars);
            for (var j = 0; j < keys.length; j++) {
                var k = keys[j];
                if (k.toLowerCase().indexOf('coordinator') !== -1) {
                    try {
                        coordinator = delegate.valueForKey_(k);
                        if (coordinator && !coordinator.isNull()) {
                            console.log("[*] Found coordinator at: " + k);
                            break;
                        }
                    } catch(e) {}
                }
            }
        }

        if (!coordinator) {
            console.log("[-] No coordinator found");
            console.log("    Delegate ivars: " + Object.keys(delegateIvars).join(", "));
            return null;
        }

        // ── 2. Find userSession ──────────────────────────────────────
        var session = null;
        var sessionNames = ['_userSession', '_session', '_currentSession'];
        for (var s = 0; s < sessionNames.length; s++) {
            try {
                session = coordinator.valueForKey_(sessionNames[s]);
                if (session && !session.isNull()) break;
                session = null;
            } catch(e) {}
        }

        if (!session) {
            var coordIvars = ObjC.Object(coordinator).$ivars;
            var ckeys = Object.keys(coordIvars);
            for (var c = 0; c < ckeys.length; c++) {
                if (ckeys[c].toLowerCase().indexOf('session') !== -1) {
                    try {
                        session = coordinator.valueForKey_(ckeys[c]);
                        if (session && !session.isNull()) {
                            console.log("[*] Found session at: " + ckeys[c]);
                            break;
                        }
                    } catch(e) {}
                }
            }
        }

        if (!session) {
            console.log("[-] No session found");
            return null;
        }

        // ── 3. Get user info ─────────────────────────────────────────
        var user = null;
        try { user = session.valueForKey_("user"); } catch(e) {}
        if (!user) try { user = session.valueForKey_("_user"); } catch(e) {}

        var username = "unknown";
        var pk = "unknown";
        if (user && !user.isNull()) {
            try { username = user.valueForKey_("username").toString(); } catch(e) {}
            try { pk = user.valueForKey_("pk").toString(); } catch(e) {}
        }

        // ── 4. Get bearer from authHeaderManager ─────────────────────
        var bearer = "";
        var authPaths = [
            ["authHeaderManager", "_authHeaderStore", "_authHeaders"],
            ["_authHeaderManager", "_authHeaderStore", "_authHeaders"],
            ["authHeaderManager", "_authHeaders"],
        ];

        for (var p = 0; p < authPaths.length; p++) {
            try {
                var obj = session;
                for (var step = 0; step < authPaths[p].length; step++) {
                    obj = obj.valueForKey_(authPaths[p][step]);
                    if (!obj || obj.isNull()) break;
                }
                if (obj && !obj.isNull()) {
                    var allKeys = obj.allKeys();
                    for (var ak = 0; ak < allKeys.count(); ak++) {
                        var key = allKeys.objectAtIndex_(ak).toString();
                        var val = obj.objectForKey_(allKeys.objectAtIndex_(ak)).toString();
                        if (val.indexOf("Bearer IGT:2:") !== -1) {
                            bearer = val;
                            pk = key;
                            break;
                        }
                    }
                    if (bearer) break;
                }
            } catch(e) {}
        }

        if (!bearer) {
            console.log("[-] No bearer found, trying alternative paths...");
            var sessIvars = ObjC.Object(session).$ivars;
            var skeys = Object.keys(sessIvars);
            console.log("    Session ivars (auth-related): " + skeys.filter(function(k) {
                return k.indexOf("auth") !== -1 || k.indexOf("header") !== -1 || k.indexOf("token") !== -1;
            }).join(", "));
            return null;
        }

        // ── 5. Get User-Agent from NSUserDefaults ────────────────────
        var defaults = ObjC.classes.NSUserDefaults.standardUserDefaults();
        var userAgent = "";
        try {
            var ua = defaults.stringForKey_("UserAgent");
            if (ua) userAgent = ua.toString();
        } catch(e) {}

        // ── 6. Get FamilyDeviceID ────────────────────────────────────
        var deviceId = "";
        try {
            var did = defaults.stringForKey_("kFBFamilyDeviceIDBackupKey");
            if (did) deviceId = did.toString();
        } catch(e) {}

        // ── 7. Build result ──────────────────────────────────────────
        var result = {
            "bearer": bearer,
            "ds_user_id": pk,
            "username": username,
            "device_id": deviceId,
            "user_agent": userAgent,
            "app_id": "1546306509211461",
            "captured_at": new Date().toISOString()
        };

        // ── 8. Save to file on iPhone ────────────────────────────────
        var jsonStr = ObjC.classes.NSString.stringWithString_(JSON.stringify(result, null, 2));
        jsonStr.writeToFile_atomically_encoding_error_("/tmp/th_bearer.json", true, 4, NULL);

        // Print to stdout for shell script capture
        console.log("BEARER_JSON:" + JSON.stringify(result));

        return result;

    } catch(e) {
        console.log("[-] Error: " + e);
        return null;
    }
}

var result = extract();
if (result) {
    console.log("\n[+] Bearer captured for @" + result.username + " (pk=" + result.ds_user_id + ")");
    console.log("[+] UA: " + result.user_agent);
    console.log("[+] Device: " + result.device_id);
    console.log("[+] Saved to /tmp/th_bearer.json");
} else {
    console.log("\n[-] Failed to capture bearer");
}
