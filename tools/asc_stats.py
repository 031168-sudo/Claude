#!/usr/bin/env python3
"""Проверка доступа к статистике App Store Connect (без изменения данных).

Запуск: python3 tools/asc_stats.py
Нужны ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_P8.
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
    {
        "iss": ISS,
        "iat": int(time.time()),
        "exp": int(time.time()) + 900,
        "aud": "appstoreconnect-v1",
    },
    make_key(KEY),
    algorithm="ES256",
    headers={"kid": KID},
)
H = {"Authorization": "Bearer " + TOKEN}


def show(label, method, path, **kwargs):
    r = requests.request(method, BASE + path, headers=H, timeout=120, **kwargs)
    print(f"### {label} HTTP {r.status_code}")
    try:
        j = r.json()
        print(json.dumps(j, ensure_ascii=False)[:3000])
    except Exception:
        print(repr(r.text[:500]))
    return r


kind = os.environ.get("ASC_KEY_KIND", "team")
print("key kind check:", kind)

r = requests.get(
    BASE + "/v1/apps",
    headers=H,
    params={"filter[bundleId]": BUNDLE_ID},
    timeout=120,
)
apps = r.json().get("data", [])
if not apps:
    raise SystemExit("App not found: " + r.text[:500])
aid = apps[0]["id"]
print("APP", aid)

show(
    "ANALYTICS REQUESTS",
    "GET",
    f"/v1/apps/{aid}/analyticsReportRequests",
    params={
        "filter[accessType]": "ONE_TIME_SNAPSHOT,ONGOING",
        "limit": 50,
    },
)
show(
    "SALES REPORTS NO PARAMS",
    "GET",
    "/v1/salesReports",
)
show(
    "SALES REPORTS WITH PARAMS",
    "GET",
    "/v1/salesReports",
    params={
        "filter[frequency]": "DAILY",
        "filter[reportSubType]": "SUMMARY",
        "filter[reportType]": "SALES",
        "filter[version]": "1_0",
    },
)
show(
    "FINANCE REPORTS NO PARAMS",
    "GET",
    "/v1/financeReports",
)
