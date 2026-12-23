# -*- coding: utf-8 -*-
"""2027학년도 정시모집 경쟁률 수집

    python -X utf8 collect.py                       # 주소가 있고 settings.json에서 수집을 켠 대학 전체
    python -X utf8 collect.py --host jinhak         # 접수 대행사 하나만 (jinhak / uway / own)
    python -X utf8 collect.py --only u002,u160      # 대학 몇 곳만
    python -X utf8 collect.py --feed 파일또는주소    # 다른 곳에서 모은 자료를 합친다(더 새 기록만)
    python -X utf8 collect.py --feed-out 파일        # 이번에 모은 것과 지금 주소 목록을 따로 쓴다(다른 곳에 보낼 때)

결과: data/latest.json(지금 값), data/history.json(지원인원 추이), data/snapshots/(회차별 보관)

지키는 것
  - universities.json 에 적힌 주소만 연다. 주소를 추측해 열지 않는다.
  - 접수 대행사마다 요청 사이를 띄우고, 거절(403·429)이 이어지면 그 회차에는 더 열지 않는다.
  - 화면의 학년도가 올해가 아니거나 정시모집이 아니면 값을 쓰지 않는다(전년도 화면·수시 화면).
  - 화면 제목이 다른 대학의 것이면 값을 쓰지 않는다(주소를 잘못 이은 경우).
  - 이번에 읽지 못한 대학은 직전 값을 그대로 두고 '직전 자료'로 표시한다.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

import ratio_page as page

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
KST = dt.timezone(dt.timedelta(hours=9))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
HOSTS = {"jinhak": "addon.jinhakapply.com", "uway": "ratio.uwayapply.com", "own": "*"}


def now():
    return dt.datetime.now(KST).replace(tzinfo=None)


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, obj, indent=None):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"))
    os.replace(tmp, path)


def host_of(url):
    m = re.match(r"https?://([^/]+)", url or "")
    return m.group(1).lower() if m else ""


def host_key(url):
    h = host_of(url)
    return h if h in HOSTS.values() else "*"


def urls_of(uni, year):
    """올해 주소 [(캠퍼스 이름, 주소)]. 캠퍼스마다 화면이 따로 있는 대학은 여러 개다"""
    v = (uni.get("ratio") or {}).get(str(year)) or ""
    if isinstance(v, str):
        return [("", v)] if v else []
    return [(n, u) for n, u in v]


# ------------------------------------------------------------------ 요청

class Gate:
    """접수 대행사 하나에 대한 요청 간격과 중지 장치"""

    def __init__(self, conf):
        self.conf, self.lock, self.last, self.refused = conf, threading.Lock(), 0.0, 0

    def wait(self):
        with self.lock:
            rest = self.last + self.conf.get("gap", 1.0) - time.time()
            if rest > 0:
                time.sleep(rest)
            self.last = time.time()

    @property
    def closed(self):
        return self.refused >= 3


def fetch(url, gate, timeout=25):
    """(원문 바이트, 오류 문구)"""
    err = ""
    for turn in range(2):
        if gate.closed:
            return None, "요청이 거절되어 이번 회차에는 열지 않음"
        gate.wait()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.8", "Accept-Language": "ko-KR,ko;q=0.9",
                                                       "Accept-Encoding": "gzip", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            gate.refused = 0
            return raw, ""
        except urllib.error.HTTPError as e:
            err = "HTTP %d" % e.code
            if e.code in (403, 429):
                gate.refused += 1
                time.sleep(3)
            if e.code == 404:
                break
        except Exception as e:                                   # 시간 초과·연결 끊김
            err = type(e).__name__
            time.sleep(1.5)
    return None, err


# ------------------------------------------------------------------ 한 대학

def fill_gun(rec, uni):
    """화면에 군이 적혀 있지 않고 모집요강의 군이 하나뿐이면 그 군으로 본다"""
    guns = uni.get("guns") or ""
    if len(guns) == 1:
        for t in rec["types"]:
            if not t["gun"]:
                t["gun"] = guns


WHO = {}                                                          # 대학 이름 → [(번호, 괄호 안의 캠퍼스 이름들)]


def core(name):
    return re.sub(r"\([^)]*\)|\s|^국립", "", name).replace("대학교", "")


def know(unis):
    """대학 이름을 익혀 둔다. 주소를 잘못 이은 화면을 가려낼 때 쓴다"""
    WHO.clear()
    for u in unis:
        m = re.search(r"\(([^)]*)\)", u["name"])
        WHO.setdefault(core(u["name"]), []).append((u["id"], re.split(r"[·,]", m.group(1)) if m else []))


def stranger(text, uni):
    """화면 제목이 목록에 있는 다른 대학이나 다른 캠퍼스의 것이면 그 이름을 돌려준다. 제목에 대학 이름이 없으면 그냥 넘어간다"""
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    title = re.sub(r"\s+", "", html.unescape(m.group(1))) if m else ""
    m = re.search(r"[가-힣]+?대학교", title)
    if not m:
        return ""
    name, mine = core(m.group(0)), core(uni["name"])
    if name != mine:
        return m.group(0) if name in WHO else ""
    here = [x for i, c in WHO.get(mine, []) if i == uni["id"] for x in c]
    other = [x for i, c in WHO.get(mine, []) if i != uni["id"] for x in c if x in title]
    return "%s(%s)" % (m.group(0), other[0]) if other and not any(x in title for x in here) else ""


def judge(parsed, uni, year, season):
    """이 화면을 올해 정시 값으로 써도 되는가 → (상태, 까닭)"""
    if not parsed["types"]:
        return "wait", "아직 표가 없는 화면"
    if parsed["year"] and parsed["year"] != year:
        return "wait", "%d학년도 화면" % parsed["year"]
    if parsed["season"] and parsed["season"] != season:
        return "wait", "%s 화면" % parsed["season"]
    if not parsed["year"] and not (parsed["asOf"] or "").startswith((str(year), "%d-12" % (year - 1))) and not uni.get("trust"):
        return "wait", "학년도 표시가 없는 화면"
    return "ok", ""


def read_page(raw, uni, year, season, at):
    text = page.decode(raw)
    parsed = page.parse_page(text)
    state, why = judge(parsed, uni, year, season)
    other = stranger(text, uni)
    if other:
        state, why = "wait", "다른 대학의 화면(%s)" % other
    asof = parsed["asOf"]
    if asof and (asof > (at + dt.timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M") or asof[:10] < "%d-12-01" % (year - 1)):
        asof = None                                              # 마감 예고 시각 등을 잘못 읽은 것
    rec = {"status": state, "asOf": asof, "final": parsed["final"], "until": parsed["until"],
           "fetchedAt": at.strftime("%Y-%m-%dT%H:%M"), "total": parsed["total"], "types": parsed["types"], "units": parsed["units"],
           "check": parsed["check"]}
    if why:
        rec["note"] = why
    fill_gun(rec, uni)
    return rec


def collect_one(uni, urls, gates, year, season):
    parts = []
    for label, url in urls:
        raw, err = fetch(url, gates[host_key(url)])
        at = now()
        if raw is None:
            return {"status": "error", "note": err, "fetchedAt": at.strftime("%Y-%m-%dT%H:%M")}
        try:
            rec = read_page(raw, uni, year, season, at)
        except Exception as e:                                   # 화면 모양이 바뀐 대학 하나 때문에 멈추지 않는다
            return {"status": "error", "note": "읽기 오류 %s" % type(e).__name__, "fetchedAt": at.strftime("%Y-%m-%dT%H:%M")}
        if rec["status"] != "ok":                                # 캠퍼스 하나라도 읽지 못하면 반쪽 합계를 내지 않는다
            return rec
        parts.append((label, rec))
    return parts[0][1] if len(parts) == 1 else join(parts)


def join(parts):
    """캠퍼스마다 나뉜 화면을 한 대학으로 합친다"""
    out = dict(parts[0][1], types=[], units=[])
    for label, r in parts:
        n = len(out["types"])
        out["types"] += [dict(t, campus=t.get("campus") or label) for t in r["types"]]
        out["units"] += [dict(u, t=u["t"] + n) for u in r["units"]]
    recs = [r for _label, r in parts]
    q, a = sum(r["total"]["quota"] or 0 for r in recs), sum(r["total"]["app"] or 0 for r in recs)
    out["total"] = {"quota": q, "app": a, "ratio": page.divide(a, q)}
    out["final"] = all(r["final"] for r in recs)
    out["asOf"] = min((r["asOf"] for r in recs if r["asOf"]), default=None)
    states = {r["check"]["total"] for r in recs}
    out["check"] = {"total": "diff" if "diff" in states else "none" if "none" in states else "ok",
                    "tables": [sum(r["check"]["tables"][i] for r in recs) for i in (0, 1)],
                    "types": [sum(r["check"]["types"][i] for r in recs) for i in (0, 1)],
                    "notes": [x for r in recs for x in r["check"]["notes"]]}
    return out


# ------------------------------------------------------------------ 합치기

def keep(prev, got):
    """이번 결과(got)와 직전 값(prev)에서 화면에 쓸 기록을 고른다"""
    if got["status"] == "ok":
        return got
    if prev and prev.get("types") and prev["status"] in ("ok", "stale"):
        return dict(prev, status="stale", note=got.get("note", ""))
    return {k: got[k] for k in ("status", "note", "fetchedAt") if k in got}


def read_feed(src):
    if re.match(r"https?://", src):
        try:
            with urllib.request.urlopen(urllib.request.Request(src + ("&" if "?" in src else "?") + "t=%d" % time.time(), headers={"User-Agent": UA}), timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            print("합칠 자료를 열지 못함:", type(e).__name__, e)
            return None
    return load(src)


def take_addresses(unis, feed, year):
    """보내온 자료에 적힌 주소·접수 시각·수집 여부로 universities.json 을 맞춘다. 주소는 자료를 보내는 쪽이 기준이다"""
    n = 0
    for u in unis:
        x = (feed.get("unis") or {}).get(u["id"])
        if not x:
            continue
        old = json.dumps(u, sort_keys=True)
        u.setdefault("ratio", {})[str(year)] = x["link"]
        for k in ("open", "close"):
            if x.get(k):
                u[k] = x[k]
        u.pop("collect", None)
        if x.get("collect") is False:
            u["collect"] = False
        n += json.dumps(u, sort_keys=True) != old
    if n:
        save(os.path.join(ROOT, "universities.json"), unis, indent=1)
        print("보내온 주소로 바꾼 대학 %d곳" % n)


def add_history(hist, recs):
    for uid, r in recs.items():
        if r.get("status") != "ok" or not r.get("total"):
            continue
        h = hist.setdefault(uid, [])
        at = r["asOf"] or r["fetchedAt"]
        if h and (h[-1][0] >= at or (h[-1][1] == r["total"]["app"] and not r["final"])):
            continue
        h.append([at, r["total"]["app"]])
        del h[:-300]


def main():
    ap = argparse.ArgumentParser(description="2027학년도 정시모집 경쟁률 수집")
    ap.add_argument("--host", choices=list(HOSTS), action="append", help="접수 대행사 하나만")
    ap.add_argument("--only", default="", help="대학 번호(쉼표로 여러 곳)")
    ap.add_argument("--feed", default="", help="합칠 자료(파일 또는 주소)")
    ap.add_argument("--feed-out", default="", help="이번에 모은 것만 쓸 파일")
    ap.add_argument("--out", default=os.path.join(DATA, "latest.json"))
    ap.add_argument("--no-snapshot", action="store_true")
    a = ap.parse_args()

    conf = load(os.path.join(ROOT, "settings.json"))
    year, season = conf["year"], conf["season"]
    unis = load(os.path.join(ROOT, "universities.json"))
    know(unis)
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    want = {HOSTS[h] for h in a.host} if a.host else None
    prev = load(a.out, {}) or {}
    prev = prev.get("universities", {}) if prev.get("year") == year else {}
    started = now()
    feed = read_feed(a.feed) if a.feed else None
    if feed and feed.get("year") != year:
        feed = None
    if feed:
        take_addresses(unis, feed, year)

    jobs, recs = [], {}
    for u in unis:
        urls = urls_of(u, year)
        k = host_key(urls[0][1]) if urls else ""
        on = u.get("collect", True) and all(conf["hosts"].get(host_key(x), {}).get("collect") for _n, x in urls)
        if not urls:
            recs[u["id"]] = {"status": "none"}
        elif not on:
            recs[u["id"]] = {"status": "off"}
        elif (only and u["id"] not in only) or (want and k not in want):
            recs[u["id"]] = prev.get(u["id"]) or {"status": "wait"}
        else:
            jobs.append((u, urls, k))
        if recs.get(u["id"], {}).get("status") in ("none", "off") and prev.get(u["id"], {}).get("types"):
            recs[u["id"]] = prev[u["id"]]                        # 다른 곳에서 모아 합친 값은 지우지 않는다

    # 대행사마다 따로 줄을 세워 동시에 진행한다
    lanes, gates, fresh = {}, {k: Gate(c) for k, c in conf["hosts"].items()}, {}
    for j in jobs:
        lanes.setdefault(j[2], []).append(j)
    pools, futs = [], {}
    for k, js in lanes.items():
        pool = cf.ThreadPoolExecutor(max_workers=conf["hosts"][k].get("workers", 1))
        pools.append(pool)
        for u, urls, _k in js:
            futs[pool.submit(collect_one, u, urls, gates, year, season)] = u
    for f in cf.as_completed(futs):
        fresh[futs[f]["id"]] = f.result()
    for pool in pools:
        pool.shutdown()
    for uid, got in fresh.items():
        recs[uid] = keep(prev.get(uid), got)

    if feed:
        n = 0
        for uid, r in feed["universities"].items():
            mine = recs.get(uid, {})
            if r.get("types") and (not mine.get("types") or (r.get("fetchedAt") or "") > (mine.get("fetchedAt") or "")):
                recs[uid] = r
                n += 1
        print("합친 대학 %d곳 (보낸 때 %s)" % (n, feed.get("generatedAt")))

    out = {"year": year, "season": season, "generatedAt": now().strftime("%Y-%m-%dT%H:%M"),
           "universities": {u["id"]: recs[u["id"]] for u in unis if u["id"] in recs}}
    save(a.out, out)
    if a.feed_out:
        info = {u["id"]: dict({"link": u["ratio"][str(year)], "open": u.get("open"), "close": u.get("close")}, **({"collect": False} if u.get("collect") is False else {}))
                for u in unis if urls_of(u, year)}
        save(a.feed_out, dict(out, universities={k: out["universities"][k] for k in fresh}, unis=info))
    hist_path = os.path.join(os.path.dirname(os.path.abspath(a.out)), "history.json")
    hist = load(hist_path, {}) or {}
    add_history(hist, out["universities"])
    save(hist_path, hist)
    got_ok = [k for k, r in fresh.items() if r["status"] == "ok"]
    if got_ok and not a.no_snapshot:
        path = os.path.join(DATA, "snapshots", "%d_%s.json.gz" % (year, started.strftime("%Y%m%d_%H%M")))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

    report(unis, recs, fresh, started)


def report(unis, recs, fresh, started):
    name = {u["id"]: u["name"] for u in unis}
    count = {}
    for r in recs.values():
        count[r["status"]] = count.get(r["status"], 0) + 1
    words = {"ok": "이번에 읽음", "stale": "직전 자료", "wait": "올해 화면 아님·접수 전", "error": "열지 못함", "off": "수집 끔(링크만)", "none": "주소 없음"}
    print("[%s] %d곳 요청, %.0f초" % (started.strftime("%m-%d %H:%M"), len(fresh), (now() - started).total_seconds()))
    print("  " + ", ".join("%s %d" % (words[k], count[k]) for k in words if count.get(k)))
    same = {}
    for uid, r in fresh.items():
        if r["status"] in ("error", "wait") and r.get("note"):
            same.setdefault(("열지 못함" if r["status"] == "error" else "쓰지 않음") + ": " + r["note"], []).append(name[uid])
        elif r["status"] == "ok" and (r["check"]["total"] in ("diff", "empty") or r["check"]["tables"][0] != r["check"]["tables"][1]):
            print("  합계 확인:", uid, name[uid], "; ".join(r["check"]["notes"][:2]))
    for why, who in same.items():
        print("  %s %d곳 - %s%s" % (why, len(who), ", ".join(sorted(who)[:12]), " 등" if len(who) > 12 else ""))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
