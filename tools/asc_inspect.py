#!/usr/bin/env python3
"""Отчёт о состоянии приложения Alfanomy в App Store Connect (без секретов).

Запуск: python3 asc_inspect.py  (нужны ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_P8)
"""
import json
import os
import time

import jwt
import requests

BASE = "https://api.appstoreconnect.apple.com"
BUNDLE_ID = os.environ.get("BUNDLE_ID", "ru.alfanomy.mapp")
KID = os.environ["ASC_KEY_ID"].strip()
ISS = os.environ["ASC_ISSUER_ID"].strip()
KEY = os.environ["ASC_KEY_P8"]


def make_key(text):
    body = "".join(
        text.replace("-----BEGIN PRIVATE KEY-----", "")
        .replace("-----END PRIVATE KEY-----", "")
        .split()
    )
    return "-----BEGIN PRIVATE KEY-----\n" + "\n".join(
        body[i : i + 64] for i in range(0, len(body), 64)
    ) + "\n-----END PRIVATE KEY-----\n"


TOKEN = jwt.encode(
    {"iss": ISS, "iat": int(time.time()), "exp": int(time.time()) + 900, "aud": "appstoreconnect-v1"},
    make_key(KEY),
    algorithm="ES256",
    headers={"kid": KID},
)
H = {"Authorization": "Bearer " + TOKEN}


def get(path, params=None):
    r = requests.get(BASE + path, headers=H, params=params, timeout=60)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"raw": r.text[:300]}


def dump(label, obj):
    print(f"### {label}")
    print(json.dumps(obj, ensure_ascii=False, indent=1)[:30000])


code, apps = get("/v1/apps", {"filter[bundleId]": BUNDLE_ID})
if code != 200 or not apps.get("data"):
    print("APPS_ERROR", code, str(apps)[:1000])
    raise SystemExit(1)
app = apps["data"][0]
app_id = app["id"]
print("APP", app_id, json.dumps(app["attributes"], ensure_ascii=False))

# Версии, локализации, наборы скриншотов, привязанная сборка, review detail
code, versions = get(
    f"/v1/apps/{app_id}/appStoreVersions",
    {"filter[platform]": "IOS", "limit": 20, "include": "build"},
)
dump("VERSIONS", versions)

for v in versions.get("data", []):
    vid = v["id"]
    vs = v["attributes"].get("versionString")
    st = v["attributes"].get("appStoreState")
    code, locs = get(f"/v1/appStoreVersions/{vid}/appStoreVersionLocalizations", {"limit": 50})
    dump(f"VERSION {vs} ({st}) LOCS", locs)
    for loc in locs.get("data", []):
        lid = loc["id"]
        code, sets = get(
            f"/v1/appStoreVersionLocalizations/{lid}/appScreenshotSets",
            {"include": "appScreenshots", "limit": 50},
        )
        dump(f"SCREENSHOT SETS {vs} {loc['attributes'].get('locale')}", sets)
    code, rev = get(f"/v1/appStoreVersions/{vid}/appStoreReviewDetail")
    dump(f"REVIEW DETAIL {vs}", rev)

# Сборки TestFlight
code, builds = get(
    f"/v1/builds",
    {"filter[app]": app_id, "limit": 20, "sort": "-uploadedDate", "include": "preReleaseVersion"},
)
dump("BUILDS", builds)

# Группы тестировщиков
code, groups = get(f"/v1/apps/{app_id}/betaGroups", {"limit": 50})
dump("BETA GROUPS", groups)

# Карточка приложения: локализации, возрастной рейтинг, категории
code, infos = get(
    f"/v1/apps/{app_id}/appInfos",
    {"include": "appInfoLocalizations,ageRatingDeclaration,primaryCategory,secondaryCategory", "limit": 20},
)
dump("APP INFOS", infos)

# Приватность, соглашения, цена, доступность (как получится)
for label, path, params in [
    ("APP DATA USAGES", f"/v1/apps/{app_id}/appDataUsages", None),
    ("APP DATA USAGE CATEGORIES", f"/v1/apps/{app_id}/appDataUsageCategories", None),
    ("AGREEMENTS", "/v1/agreements", None),
    ("PRICING", f"/v1/apps/{app_id}/appPriceSchedules", {"include": "baseTerritory,manualPrices", "limit": 10}),
    ("AVAILABILITY", f"/v1/apps/{app_id}/appAvailabilityV2", None),
]:
    code, res = get(path, params)
    print(f"### {label} HTTP {code}")
    print(json.dumps(res, ensure_ascii=False, indent=1)[:5000])
