# -*- coding: utf-8 -*-
"""수집한 값과 전년도 최종 경쟁률을 이어 화면 자료를 만든다.

    python -B -X utf8 build.py            # docs/index.html + docs/data.json (게시용)
    python -B -X utf8 build.py --embed    # 2027jeongsi-ratio.html (자료를 넣은 파일 하나)
    python -B -X utf8 build.py --demo     # demo/ : 2026학년도 최종 자료로 채운 시험 화면(비교 기준은 2025학년도)

template.html 만 직접 고친다. docs/·demo/ 와 2027jeongsi-ratio.html 은 이 스크립트가 만든다.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys

import ratio_page as page

ROOT = os.path.dirname(os.path.abspath(__file__))
REGIONS = ["충남", "대전", "세종", "충북", "서울", "경기", "인천", "강원", "대구", "경북", "부산", "울산", "경남", "광주", "전남", "전북", "제주"]


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ------------------------------------------------------------------ 이름 맞추기

ROMAN = str.maketrans({"Ⅰ": "1", "Ⅱ": "2", "Ⅲ": "3", "Ⅳ": "4", "①": "1", "②": "2", "③": "3"})
PUNCT = re.compile(r"[^0-9a-z가-힣]")
PAREN = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")

KINDS = [
    ("외국인·재외국민 등", r"외국인|재외국|북한이탈|탈북|결혼이주"),
    ("성인학습자", r"성인|만학도|평생|재직자|선취업|취업자"),
    ("지역인재", r"지역인재|지역의료|지역메디|지역기회|지역균형"),
    ("농어촌", r"농어촌|농·어촌|농ㆍ어촌|농\.어촌|도서·벽지|도서벽지|서해5도|서해 5도"),
    ("특성화고", r"특성화|직업계|마이스터"),
    ("장애인 등", r"장애|특수교육"),
    ("기회균형", r"기회균|기초생활|기초수급|기초및|차상위|저소득|고른기회|사회배려|사회적배려|사회통합|한부모|수급|교육기회|경제배려|교육배려|보훈|국가유공|사회기여|기초\)"),
    ("계약학과·군", r"계약학과|조기취업|국방|군사|사이버|안보|항공시스템공학"),
    ("체육·예술 특기", r"특기자|경기실적|경기입상|입상실적|선수경력"),
]
KINDS = [(n, re.compile(p)) for n, p in KINDS]


def kind_of(name, how=""):
    """전형 종류. 이름에 걸리는 말이 없으면 '일반'"""
    s = name.replace(" ", "")
    for n, p in KINDS:
        if p.search(s):
            return n
    return "일반"


def basis_of(name, how=""):
    """전형 요소의 큰 갈래: 수능 / 실기 / 교과 / 종합"""
    s = (name + " " + (how or "")).replace(" ", "")
    if re.search(r"실기|예체능|예능|체능|포트폴리오", s) and not re.search(r"예체능제외", s):
        return "실기"
    if "교과" in s:
        return "교과"
    if re.search(r"종합|서류", s):
        return "종합"
    return "수능"


def tkey(name):
    s = name.lower().translate(ROMAN).replace("특별전형", "").replace("전형", "")
    s = re.sub(r"수능위주|실기/실적위주|실기위주|학생부교과|학생부종합|대학수학능력시험", lambda m: {"수능위주": "수능", "실기/실적위주": "실기", "실기위주": "실기"}.get(m.group(0), m.group(0)), s)
    return PUNCT.sub("", s).replace("학생", "")


CHOICE = re.compile(r"(?:전공자율선택제|자율전공선택제|전공자율선택)$")
TAIL = re.compile(r"^[^()\[\]]*?(?:계열|대학|학부|학과|캠퍼스)\s*[-–\s]\s*(\S.*)$")
BUNDLE = re.compile(r"\s외\s*(\d+)\s*개.*$")


def ukeys(name):
    """모집단위 이름의 맞춤 열쇠: 그대로 → 괄호 빼고 → 끝의 학과·학부·전공까지 빼고"""
    s = name.lower().translate(ROMAN)
    a = PUNCT.sub("", s)
    b = PUNCT.sub("", PAREN.sub("", s)) or a
    b = CHOICE.sub("", b) or b
    c = re.sub(r"(학과군|학과|학부|전공|과)$", "", b)
    return a, b, c if len(c) >= 2 else b


def wide(u):
    """단과대학·계열을 이름에 붙여 적거나 떼어 적은 차이를 덮는 열쇠들"""
    name = BUNDLE.sub("", u["unit"])
    keys = set(ukeys(name)[:2]) | set(ukeys((u.get("college") or "") + " " + name)[:2])
    m = TAIL.match(name)
    if m:
        keys |= set(ukeys(m.group(1))[:2])
    return {k for k in keys if len(k) > 1}


def front(u):
    """'인문학부 국어국문학과 | 사학과 | 철학과'처럼 전공을 나열한 이름의 앞말"""
    m = re.match(r"^(\S+(?:계열|대학|학부|학과))\s+(.*[|,/].*)$", BUNDLE.sub("", u["unit"]))
    return {PUNCT.sub("", m.group(1).lower())} if m else set()


def attach(cur, old):
    """cur(올해)의 전형·모집단위마다 old(전년도)의 짝을 찾는다 → (전형 짝, 모집단위 짝)"""
    ct, ot = cur["types"], old["types"]
    for ts in (ct, ot):
        for t in ts:
            t["_k"], t["_kind"], t["_b"] = tkey(t["name"]), kind_of(t["name"]), basis_of(t["name"], t.get("how"))
            t["_c"] = PUNCT.sub("", (t.get("campus") or "").replace("캠퍼스", "").lower())

    def camp_ok(a, b):
        return not a["_c"] or not b["_c"] or a["_c"] == b["_c"]
    # 전형
    tp, used = {}, set()
    for rule in (lambda a, b: a["gun"] == b["gun"] and a["_k"] == b["_k"] and a["_c"] == b["_c"],
                 lambda a, b: a["gun"] == b["gun"] and a["_k"] == b["_k"],
                 lambda a, b: a["gun"] == b["gun"] and a["_kind"] == b["_kind"] and a["_b"] == b["_b"],
                 lambda a, b: a["gun"] == b["gun"] and a["_kind"] == b["_kind"] and a["_kind"] != "일반"):
        for i, a in enumerate(ct):
            if i in tp:
                continue
            c = [j for j, b in enumerate(ot) if j not in used and camp_ok(a, b) and rule(a, b)]
            back = [x for x, b in enumerate(ct) if x not in tp and c and camp_ok(b, ot[c[0]]) and rule(b, ot[c[0]])]
            if len(c) == 1 and len(back) == 1:
                tp[i] = c[0]
                used.add(c[0])
    # 모집단위
    idx = [{}, {}, {}]
    for j, u in enumerate(old["units"]):
        if u.get("bundle"):
            continue
        for lv, k in enumerate(ukeys(u["unit"])):
            idx[lv].setdefault(k, []).append(j)
    here = [{}, {}, {}]
    for u in cur["units"]:
        for lv, k in enumerate(ukeys(u["unit"])):
            here[lv].setdefault((u["t"], k), []).append(u)

    def fits(i, j, u, v):
        a, b = ct[i], ot[j]
        if not camp_ok(a, b) or a["_kind"] != b["_kind"]:
            return None
        same = 0 if tp.get(i) == j else 1 if a["_k"] == b["_k"] else 2 if a["_b"] == b["_b"] else 3
        return (0 if a["gun"] == b["gun"] or not a["gun"] or not b["gun"] else 4) + same
    up = {}
    for n, u in enumerate(cur["units"]):
        for lv, k in enumerate(ukeys(u["unit"])):
            if lv and len(here[lv][(u["t"], k)]) > 1:
                continue
            best = {}
            for j in idx[lv].get(k, ()):
                f = fits(u["t"], old["units"][j]["t"], u, old["units"][j])
                if f is not None:
                    best.setdefault(f, []).append(j)
            if not best:
                continue
            c = best[min(best)]
            if len(c) > 1:                                       # 이름이 같은 모집단위가 여럿이면 단과대학·캠퍼스로 가린다
                same = [j for j in c if old["units"][j]["college"] and old["units"][j]["college"] == u["college"]]
                c = same if len(same) == 1 else c
            if len(c) == 1:
                up[n] = c[0]
                break
    # 남은 것: 짝이 된 전형 안에서 표기만 다른 이름을 잇는다(양쪽에서 하나뿐일 때만)
    for same in (lambda a, b: wide(a) & wide(b), lambda a, b: front(a) & wide(b) or wide(a) & front(b)):
        left = [n for n in range(len(cur["units"])) if n not in up and cur["units"][n]["t"] in tp]
        taken = set(up.values())
        rest = [j for j, u in enumerate(old["units"]) if j not in taken and not u.get("bundle")]
        pair, back = {}, {}
        for n in left:
            u = cur["units"][n]
            c = [j for j in rest if old["units"][j]["t"] == tp[u["t"]] and same(u, old["units"][j])]
            if len(c) == 1:
                pair[n] = c[0]
                back.setdefault(c[0], []).append(n)
        for n, j in pair.items():
            if len(back[j]) == 1:
                up[n] = j
    # 모집인원을 함께 쓰는 모집단위 묶음 ↔ 전년도의 '○○학과 외 N개 학과' 줄
    groups = []
    for n, u in enumerate(cur["units"]):
        if u.get("shared"):
            g = groups[-1] if groups else None
            if g and g[-1] == n - 1 and all(cur["units"][g[0]][k] == u[k] for k in ("t", "quota", "ratio")):
                g.append(n)
            else:
                groups.append([n])
    for g in groups:
        i = cur["units"][g[0]]["t"]
        if i not in tp or any(n in up for n in g):
            continue
        keys = set().union(*(wide(cur["units"][n]) for n in g))
        c = [j for j, u in enumerate(old["units"]) if u.get("bundle") and u["t"] == tp[i] and keys & wide(u)]
        if len(c) == 1:
            up.update({n: c[0] for n in g})
    return tp, up


# ------------------------------------------------------------------ 화면 자료

def slim(x):
    return round(x, 2) if isinstance(x, float) else x


def pack(uni, rec, old, year, conf):
    """대학 하나 → 화면에서 쓰는 짧은 모양"""
    url = (uni.get("ratio") or {}).get(str(year)) or ""          # 캠퍼스마다 화면이 따로면 [[이름, 주소], …]
    host = re.match(r"https?://([^/]+)", url if isinstance(url, str) else url[0][1])
    src = conf["hosts"].get(host.group(1), conf["hosts"]["*"])["name"] if host else ""
    d = {"i": uni["id"], "n": uni["name"], "r": uni["region"], "g": uni.get("guns") or "", "o": uni.get("open") or "", "c": uni.get("close") or ""}
    if uni.get("regions"):
        d["rr"] = uni["regions"]
    for k, v in (("cn", uni.get("closeNote")), ("h", uni.get("admissionUrl")), ("l", url), ("v", src)):
        if v:
            d[k] = v
    if old:
        t = old["total"]
        d["p"] = [t["quota"], t["app"], slim(t["ratio"])]
        by = {}
        for x in old["types"]:
            if x["gun"] and x["quota"]:                          # 모집인원이 정해지지 않은 전형은 군 합계에 넣지 않는다
                g = by.setdefault(x["gun"], [0, 0, 0, True])
                known = x["app"] is not None                     # 어디가 입시결과에서 온 대학은 지원인원이 없다
                n = x["quota"] if known else 0 if x["ratio"] is None else x.get("base", x["quota"])      # 경쟁률을 공시한 모집단위의 모집인원
                g[0] += x["quota"]
                g[1] += x["app"] if known else (x["ratio"] or 0) * n
                g[2] += n
                g[3] = g[3] and known
        d["pg"] = {g: [q, a if known else None, page.divide(a, n)] for g, (q, a, n, known) in by.items()}
        if old["src"] == "adiga":                                # 2는 경쟁률을 공시하지 않은 모집단위가 있는 대학
            d["ps"] = 2 if any(u["ratio"] is None for u in old["units"]) else 1
    has = bool(rec and rec.get("types") and rec["status"] in ("ok", "stale"))
    d["s"] = rec["status"] if rec else "none"
    if not has:
        if d["s"] in ("ok", "stale"):
            d["s"] = "wait"
        if old:                                                  # 올해 값이 없는 동안에는 전년도 최종 값만 싣는다
            d["L"] = 1
            d["t"] = [[x["gun"], {"정원내": 1, "정원외": 2}.get(x["group"], 0), x["campus"], x["name"], "", None, None, None, kind_of(x["name"]),
                       x["quota"], x["app"], slim(x["ratio"])] for x in old["types"]]
            d["e"] = [[u["t"], u["college"], u["unit"], None, None, None, 0, u["quota"], u["app"], slim(u["ratio"])] + (["", 1] if u.get("shared") else [])
                      for u in old["units"]]
        return d, None
    d["a"] = rec.get("asOf") or rec.get("fetchedAt") or ""
    if rec.get("final"):
        d["x"] = 1
    if rec.get("until"):
        d["w"] = rec["until"]
    t = rec["total"]
    d["m"] = [t["quota"], t["app"], slim(t["ratio"])]
    tp, up = attach(rec, old) if old else ({}, {})
    d["t"] = []
    for i, x in enumerate(rec["types"]):
        o = old["types"][tp[i]] if i in tp else None
        d["t"].append([x["gun"], {"정원내": 1, "정원외": 2}.get(x["group"], 0), x["campus"], x["name"], x.get("how") or "",
                       x["quota"], x["app"], slim(x["ratio"]), kind_of(x["name"])] + ([o["quota"], o["app"], slim(o["ratio"])] if o else []))
    d["e"] = []
    for n, u in enumerate(rec["units"]):
        o = old["units"][up[n]] if n in up else None
        row = [u["t"], u["college"], u["unit"], u["quota"], u["app"], slim(u["ratio"]), 1 if u.get("shared") else u.get("limit") or 0]
        if o:
            og, ng = old["types"][o["t"]]["gun"], rec["types"][u["t"]]["gun"]
            row += [o["quota"], o["app"], slim(o["ratio"]), og if og and ng and og != ng else ""]
            if o.get("shared") or o.get("bundle"):               # 전년도에 모집인원을 함께 쓴 모집단위(경쟁률은 묶음 전체의 값)
                row.append(1)
            while row[-1] == "":
                row.pop()
        d["e"].append(row)
    return d, (len(tp), len(rec["types"]), len(up), len(rec["units"]))


def main():
    ap = argparse.ArgumentParser(description="정시모집 경쟁률 화면 만들기")
    ap.add_argument("--demo", action="store_true", help="2026학년도 최종 자료로 채운 시험 화면")
    ap.add_argument("--embed", action="store_true", help="자료를 넣은 파일 하나도 만든다")
    ap.add_argument("-v", action="store_true", help="대학별 연결 결과")
    a = ap.parse_args()
    conf = load(os.path.join(ROOT, "settings.json"))
    unis = load(os.path.join(ROOT, "universities.json"))
    year = conf["year"]
    data = os.path.join(ROOT, "data")
    if a.demo:
        year -= 1
        data = os.path.join(ROOT, "data", "demo")
    live = load(os.path.join(data, "latest.json"), {}) or {}
    old = (load(os.path.join(ROOT, "data", "final%d.json" % (year - 1)), {}) or {}).get("universities", {})
    recs = live.get("universities", {})
    out, tally = [], [0, 0, 0, 0]
    order = {r: i for i, r in enumerate(REGIONS)}
    for u in sorted(unis, key=lambda x: (order.get(x["region"], 99), x["name"])):
        d, n = pack(u, recs.get(u["id"]), old.get(u["id"]), year, conf)
        out.append(d)
        if n:
            tally = [x + y for x, y in zip(tally, n)]
            if a.v and old.get(u["id"]):
                print("%s %-22s 전형 %d/%d 모집단위 %d/%d" % (u["id"], u["name"], *n))
    pay = {"y": year, "gen": live.get("generatedAt") or dt.datetime.now().strftime("%Y-%m-%dT%H:%M"), "demo": 1 if a.demo else 0, "U": out}
    with open(os.path.join(ROOT, "template.html"), encoding="utf-8") as f:
        tpl = f.read()
    folder = os.path.join(ROOT, "demo" if a.demo else "docs")
    os.makedirs(folder, exist_ok=True)
    text = json.dumps(pay, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(folder, "data.json"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(folder, "index.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(tpl)
    if not a.demo:                                               # 다음 회차가 이어 쓸 상태(추이·직전 값)
        os.makedirs(os.path.join(folder, "state"), exist_ok=True)
        for name in ("latest.json", "history.json"):
            if os.path.exists(os.path.join(data, name)):
                shutil.copyfile(os.path.join(data, name), os.path.join(folder, "state", name))
        open(os.path.join(folder, ".nojekyll"), "w").close()
    if a.embed:
        path = os.path.join(ROOT, "%djeongsi-ratio%s.html" % (conf["year"], "-demo" if a.demo else ""))
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(tpl.replace("/*__DATA__*/null", text.replace("</", "<\\/"), 1))
        print(os.path.basename(path), "%.0f KB" % (os.path.getsize(path) / 1024))
    got = sum(1 for d in out if d.get("m"))
    print("%s: 대학 %d곳 가운데 %d곳 값 있음, 전년도 연결 전형 %d/%d 모집단위 %d/%d, data.json %.0f KB"
          % (os.path.basename(folder), len(out), got, *tally, len(text.encode("utf-8")) / 1024))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
