#!/usr/bin/env python3
"""Публикация версии Alfanomy в App Store Connect.

Режимы:
  python3 tools/asc_store.py prepare   # создать версию 2.0, тексты, скриншоты, сборка, review detail
  python3 tools/asc_store.py submit    # отправить версию на проверку Apple

Нужны секреты ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_P8 (в GitHub Actions).
Скриншоты берутся из текущей опубликованной версии в App Store (iTunes lookup)
и загружаются в новую версию. Тексты — из docs/appstore/metadata.json.
"""
import hashlib
import json
import os
import re
import struct
import sys
import tempfile
import time
from pathlib import Path

import jwt
import requests

BASE = "https://api.appstoreconnect.apple.com"
ROOT = Path(__file__).resolve().parents[1]
META = json.loads((ROOT / "docs/appstore/metadata.json").read_text(encoding="utf-8"))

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
H = {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"}


def api(method, path, body=None, ok=(200, 201, 204), quiet=False):
    r = requests.request(
        method, BASE + path, headers=H, data=json.dumps(body) if body is not None else None, timeout=120
    )
    if r.status_code not in ok:
        if not quiet:
            print(f"ERROR {method} {path} -> {r.status_code} {r.text[:1200]}")
        return None
    try:
        return r.json() if r.text else {}
    except Exception:
        return {}


def get_all(path, params=None):
    params = dict(params or {})
    params.setdefault("limit", 50)
    out = []
    url = BASE + path
    while url:
        r = requests.get(url, headers=H, params=params, timeout=120)
        if r.status_code != 200:
            print(f"ERROR GET {path} -> {r.status_code} {r.text[:1200]}")
            return out
        j = r.json()
        out.extend(j.get("data", []))
        url = j.get("links", {}).get("next")
        params = None
    return out


def app_id():
    r = requests.get(
        BASE + "/v1/apps",
        headers={"Authorization": "Bearer " + TOKEN},
        params={"filter[bundleId]": META["bundleId"]},
        timeout=120,
    )
    data = r.json().get("data", [])
    if not data:
        raise SystemExit("App not found: " + r.text[:300])
    return data[0]["id"]


def get_versions(aid):
    return get_all(f"/v1/apps/{aid}/appStoreVersions", {"filter[platform]": "IOS"})


def find_version(aid, version):
    for v in get_versions(aid):
        if v["attributes"].get("versionString") == version:
            return v
    return None


def get_version_localizations(vid):
    return get_all(f"/v1/appStoreVersions/{vid}/appStoreVersionLocalizations")


def ensure_version(aid):
    v = find_version(aid, META["version"])
    if v:
        print("version exists:", v["id"], v["attributes"].get("appStoreState"))
        return v
    res = api(
        "POST",
        "/v1/appStoreVersions",
        {
            "data": {
                "type": "appStoreVersions",
                "attributes": {
                    "versionString": META["version"],
                    "platform": "IOS",
                    "releaseType": META.get("releaseType", "AFTER_APPROVAL"),
                    "copyright": META["copyright"],
                },
                "relationships": {"app": {"data": {"type": "apps", "id": aid}}},
            }
        },
    )
    if not res:
        raise SystemExit("Не удалось создать версию " + META["version"])
    v = res["data"]
    print("version created:", v["id"], v["attributes"].get("versionString"), v["attributes"].get("appStoreState"))
    return v


def ensure_localization(vid):
    locs = get_version_localizations(vid)
    existing = {x["attributes"]["locale"]: x for x in locs}
    for loc, data in META["locales"].items():
        attrs = {
            "description": data["description"],
            "keywords": data["keywords"],
            "promotionalText": data["promotionalText"],
            "supportUrl": data["supportUrl"],
            "whatsNew": data.get("whatsNew", ""),
        }
        if loc in existing:
            lid = existing[loc]["id"]
            res = api(
                "PATCH",
                f"/v1/appStoreVersionLocalizations/{lid}",
                {"data": {"type": "appStoreVersionLocalizations", "id": lid, "attributes": attrs}},
            )
            print("localization update", loc, "ok" if res is not None else "fail")
        else:
            res = api(
                "POST",
                "/v1/appStoreVersionLocalizations",
                {
                    "data": {
                        "type": "appStoreVersionLocalizations",
                        "attributes": {"locale": loc, **attrs},
                        "relationships": {
                            "appStoreVersion": {"data": {"type": "appStoreVersions", "id": vid}}
                        },
                    }
                },
            )
            print("localization create", loc, "ok" if res is not None else "fail")


def png_size(content):
    if content[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", content[16:24])
        return w, h
    return None


def download_store_screenshots(dest):
    r = requests.get(
        "https://itunes.apple.com/lookup",
        params={"id": META["appId"], "country": "ru"},
        timeout=60,
    )
    results = r.json().get("results", [])
    if not results:
        raise SystemExit("iTunes lookup не вернул приложение")
    urls = results[0].get("screenshotUrls", [])
    files = []
    for u in urls:
        m = re.search(r"/([^/]+\.png)/\d+x\d+bb\.jpg$", u)
        name = m.group(1) if m else f"shot_{len(files) + 1}.png"
        full = re.sub(r"/\d+x\d+bb\.jpg$", "/1284x2778bb.png", u)
        rr = requests.get(full, timeout=120)
        if rr.status_code != 200:
            raise SystemExit(f"Не удалось скачать скриншот {full}: {rr.status_code}")
        content = rr.content
        size = png_size(content)
        if size != (1284, 2778):
            raise SystemExit(f"Неожиданный размер скриншота {name}: {size}, ожидали (1284, 2778)")
        path = Path(dest) / name
        path.write_bytes(content)
        files.append(path)
        print("downloaded", name, len(content), size)
    return files


def upload_file(url, data, headers):
    r = requests.put(url, headers=headers, data=data, timeout=300)
    if r.status_code >= 300:
        print("upload error", r.status_code, r.text[:400])
        return False
    return True


def ensure_screenshots(vid):
    locs = get_version_localizations(vid)
    for loc, data in META["locales"].items():
        loc_item = next((x for x in locs if x["attributes"].get("locale") == loc), None)
        if not loc_item:
            print("no localization for screenshots:", loc)
            continue
        lid = loc_item["id"]
        sets = get_all(f"/v1/appStoreVersionLocalizations/{lid}/appScreenshotSets")
        existing = next((s for s in sets if s["attributes"].get("screenshotDisplayType") == "APP_IPHONE_65"), None)
        if existing:
            shots = get_all(f"/v1/appScreenshotSets/{existing['id']}/appScreenshots")
            complete = [s for s in shots if s["attributes"].get("assetDeliveryState", {}).get("state") == "COMPLETE"]
            print("screenshots already present:", loc, len(shots), "complete:", len(complete))
            if shots:
                continue
        if not existing:
            res = api(
                "POST",
                "/v1/appScreenshotSets",
                {
                    "data": {
                        "type": "appScreenshotSets",
                        "attributes": {"screenshotDisplayType": "APP_IPHONE_65"},
                        "relationships": {
                            "appStoreVersionLocalization": {
                                "data": {"type": "appStoreVersionLocalizations", "id": lid}
                            }
                        },
                    }
                },
            )
            if not res:
                print("set create failed", loc)
                continue
            sid = res["data"]["id"]
            print("screenshot set created", loc, sid)
        else:
            sid = existing["id"]

        with tempfile.TemporaryDirectory() as tmp:
            files = download_store_screenshots(tmp)
            for f in files:
                content = f.read_bytes()
                checksum = hashlib.md5(content).hexdigest()
                payload = {
                    "data": {
                        "type": "appScreenshots",
                        "attributes": {"fileSize": len(content), "fileName": f.name},
                        "relationships": {"appScreenshotSet": {"data": {"type": "appScreenshotSets", "id": sid}}},
                    }
                }
                r = requests.post(BASE + "/v1/appScreenshots", headers=H, data=json.dumps(payload), timeout=120)
                if r.status_code not in (200, 201):
                    print("shot create failed", f.name, r.status_code, r.text[:500])
                    continue
                shot = r.json()["data"]
                shid = shot["id"]
                ok = True
                for op in shot["attributes"].get("uploadOperations", []):
                    hh = {x["name"]: x["value"] for x in op["requestHeaders"]}
                    ok = ok and upload_file(
                        op["url"], content[op["offset"] : op["offset"] + op["length"]], hh
                    )
                if not ok:
                    print("upload failed", f.name)
                    continue
                rr = requests.patch(
                    BASE + f"/v1/appScreenshots/{shid}",
                    headers=H,
                    data=json.dumps(
                        {
                            "data": {
                                "type": "appScreenshots",
                                "id": shid,
                                "attributes": {"uploaded": True, "sourceFileChecksum": checksum},
                            }
                        }
                    ),
                    timeout=120,
                )
                print("uploaded", loc, f.name, "ok" if rr.status_code < 300 else f"fail {rr.status_code} {rr.text[:300]}")


def attach_build(aid, vid):
    builds = get_all("/v1/builds", {
        "filter[app]": aid,
        "filter[preReleaseVersion.version]": META["version"],
        "sort": "-uploadedDate",
        "include": "preReleaseVersion",
    })
    valid = [b for b in builds if b["attributes"].get("processingState") == "VALID"]
    print("builds for version", META["version"], [(b["attributes"].get("version"), b["attributes"].get("processingState")) for b in builds[:8]])
    if not valid:
        print("no VALID build for", META["version"])
        return
    # уже привязана?
    cur = api("GET", f"/v1/appStoreVersions/{vid}/relationships/build", quiet=True)
    b = valid[0]
    if cur and cur.get("data") and cur["data"].get("id") == b["id"]:
        print("build already attached:", b["attributes"].get("version"))
        return
    res = api(
        "PATCH",
        f"/v1/appStoreVersions/{vid}/relationships/build",
        {"data": {"type": "builds", "id": b["id"]}},
    )
    print("attach build", b["attributes"].get("version"), "ok" if res is not None else "fail")


def ensure_review_detail(aid, vid):
    cur = api("GET", f"/v1/appStoreVersions/{vid}/appStoreReviewDetail", quiet=True)
    if cur and cur.get("data"):
        print("review detail already exists")
        return
    old = find_version(aid, "1.0")
    if not old:
        print("no 1.0 version to copy review detail from")
        return
    old_detail = api("GET", f"/v1/appStoreVersions/{old['id']}/appStoreReviewDetail", quiet=True)
    if not old_detail or not old_detail.get("data"):
        print("no review detail on 1.0")
        return
    src = old_detail["data"]["attributes"]
    keys = [
        "contactFirstName",
        "contactLastName",
        "contactPhone",
        "contactEmail",
        "demoAccountName",
        "demoAccountPassword",
        "demoAccountRequired",
        "notes",
    ]
    attrs = {k: src.get(k) for k in keys if src.get(k) is not None}
    res = api(
        "POST",
        "/v1/appStoreReviewDetails",
        {
            "data": {
                "type": "appStoreReviewDetails",
                "attributes": attrs,
                "relationships": {
                    "appStoreVersion": {"data": {"type": "appStoreVersions", "id": vid}}
                },
            }
        },
    )
    print("review detail create", "ok" if res is not None else "fail")


def prepare():
    aid = app_id()
    v = ensure_version(aid)
    vid = v["id"]
    ensure_localization(vid)
    ensure_screenshots(vid)
    attach_build(aid, vid)
    ensure_review_detail(aid, vid)
    print("PREPARE_DONE version", META["version"], "id", vid)


def submit():
    aid = app_id()
    v = find_version(aid, META["version"])
    if not v:
        raise SystemExit("Версия не найдена: " + META["version"])
    vid = v["id"]
    # Проверяем готовность
    locs = get_version_localizations(vid)
    print("localizations:", [x["attributes"].get("locale") for x in locs])
    for loc in locs:
        sets = get_all(f"/v1/appStoreVersionLocalizations/{loc['id']}/appScreenshotSets")
        for s in sets:
            shots = get_all(f"/v1/appScreenshotSets/{s['id']}/appScreenshots")
            print("shots", loc["attributes"].get("locale"), s["attributes"].get("screenshotDisplayType"), len(shots))
    cur_build = api("GET", f"/v1/appStoreVersions/{vid}/relationships/build", quiet=True)
    print("build attached:", cur_build)

    subs = get_all(f"/v1/reviewSubmissions", {"filter[app]": aid})
    sub = next((s for s in subs if s["attributes"].get("state") == "READY_FOR_REVIEW"), None)
    if not sub:
        res = api(
            "POST",
            "/v1/reviewSubmissions",
            {
                "data": {
                    "type": "reviewSubmissions",
                    "attributes": {"platform": "IOS"},
                    "relationships": {"app": {"data": {"type": "apps", "id": aid}}},
                }
            },
        )
        if not res:
            raise SystemExit("Не удалось создать reviewSubmission")
        sub = res["data"]
        print("reviewSubmission created:", sub["id"], sub["attributes"].get("state"))
    else:
        print("reviewSubmission existing:", sub["id"], sub["attributes"].get("state"))
    sid = sub["id"]
    # Проверяем, нет ли уже элемента с этой версией
    items = get_all(f"/v1/reviewSubmissions/{sid}/items")
    has_version = False
    for it in items:
        rel = it.get("relationships", {}).get("appStoreVersion", {}).get("data")
        if rel and rel.get("id") == vid:
            has_version = True
    if not has_version:
        res = api(
            "POST",
            "/v1/reviewSubmissionItems",
            {
                "data": {
                    "type": "reviewSubmissionItems",
                    "relationships": {
                        "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": sid}},
                        "appStoreVersion": {"data": {"type": "appStoreVersions", "id": vid}},
                    },
                }
            },
        )
        print("review item add", "ok" if res is not None else "fail")
    else:
        print("review item already exists")
    res = api(
        "PATCH",
        f"/v1/reviewSubmissions/{sid}",
        {"data": {"type": "reviewSubmissions", "id": sid, "attributes": {"submitted": True}}},
    )
    if res:
        print("SUBMITTED", sid, res.get("data", {}).get("attributes", {}).get("state"))
    else:
        print("SUBMIT_FAILED")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "prepare"
    if cmd == "prepare":
        prepare()
    elif cmd == "submit":
        submit()
    else:
        raise SystemExit("unknown mode " + cmd)
