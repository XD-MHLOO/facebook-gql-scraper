import time
import secrets
import random
from datetime import datetime

from tzlocal import get_localzone

def spoof_signals(user_agent, cn="https://www.facebook.com/", base_time=None):
    # Signals can be empty in GrqphQL (server still accepts) but just to pretend what req would normally send

    signals = {
        "11020": [str(get_localzone())],
        "30000": [False],
        "30001": [random.randint(1, 10)],
        "30002": [2],
        "30003": [["en-GB", "en-US", "en"]],
        "30004": [random.randint(40, 60)],
        "30005": [{"w": 1707, "h": 811}],
        "30006": [True],
        "30007": ["denied"],
        "30008": ["denied"],
        "30012": ["Google Inc."],
        "30013": [user_agent],
        "30015": ["Win32"],
        "30018": [16],
        "30022": [True],
        "30040": [str(-int(datetime.now().astimezone().utcoffset().total_seconds() / 60))],
        "30093": [0],
        "30094": [user_agent],
        "30095": [random.randint(1, 30)],
        "30106": [False, True, False, True],
        "30107": [False],
        "30109": [secrets.token_hex(32)],
    }
    RELATIVE_MS = {
        30106: [0, 25, 84, 100],
        30107: [1],
        11020: [14],
        30000: [14],
        30001: [15],
        30002: [15],
        30003: [15],
        30004: [16],
        30005: [16],
        30006: [16],
        30007: [16],
        30008: [25],
        30012: [17],
        30013: [17],
        30015: [17],
        30018: [17],
        30022: [23],
        30040: [23],
        30093: [23],
        30094: [23],
        30095: [23],
        30109: [743],
    }
    EXTRA_OCCURRENCE_STEP_MS = 80
    JITTER_MS = 1
    base_ms = int(round((base_time or time.time() - 43) * 1000))
    out = {}
    for key, vals in signals.items():
        offs = RELATIVE_MS.get(int(key), [0] * len(vals))
        out[key] = [
            {
                "t": round((base_ms + (offs[i] if i < len(offs) else
                                    offs[-1] + (i - len(offs) + 1) * EXTRA_OCCURRENCE_STEP_MS)
                            + secrets.randbelow(JITTER_MS + 1)) / 1000, 3),
                "ctx": {"cn": cn},
                "v": v,
            }
            for i, v in enumerate(vals)
        ]
    return out



"""
Signal type	| Meaning | Example value
11020	Time zone identifier	"XX/XXXX"
30000	WebDriver / browser automation indicator(Reads navigator.webdriver)	false
30001	Number of installed browser plugins
30002	Number of supported MIME types	2
30003	Browser language preferences	["en-GB","en-US","en"]
30004	Network connection round-trip time (RTT)	50
30005	Browser viewport dimensions (inner width and height)	{"w":1707,"h":811}
30006	Whether window.chrome exists	true
30007	Notification permission status	"denied"
30008	Navigator notification permission status	"denied"
30012	Browser vendor	"Google Inc."
30013	Browser application version	"user agent
30015	Operating-system platform reported by browser	"Win32"
30018	Number of logical CPU cores (hardwareConcurrency)	16
30019	Browser plugin file extensions
30022	Whether WebGL is supported	true
30040	Time zone offset from UTC, in minutes
30093	Maximum number of simultaneous touch points	0
30094	Browser User-Agent string	"user agent"
30095	Browser history length
30100	Keyboard keydown and keyup behavioral signal
30106	Mouse presence / activity signal	false, true
30107	Touch presence signal	false
30109	Canvas fingerprint value	"sha256"
38000	Heartbeat signal	
38001	Heartbeat V2 signal	
"""