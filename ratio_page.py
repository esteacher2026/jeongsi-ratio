# -*- coding: utf-8 -*-
"""정시 경쟁률 화면(진학어플라이·유웨이어플라이·대학 자체 화면)을 읽는다.

parse_page(문서) → {
  year, season, asOf, final, title,
  total : {quota, app, ratio},            # 화면에 적힌 전체 합계(없으면 전형 합)
  types : [{gun, group, campus, name, how, quota, app, ratio}],
  units : [{t(전형 번호), college, unit, quota, app, ratio, shared, limit}],
  check : {total, tables, units, notes[]}, # 화면의 합계와 맞는지 대조한 결과
}

수시 상황판(susi2027_ratio/collect.py)의 표 읽기 함수를 바탕으로, 정시 화면에 맞게 다시 짰다.
- 전형 이름·제목·칸에서 가·나·다군과 정원내·외를 떼어 낸다.
- '가군 소계', '죽전캠퍼스 정원내 소계' 같은 줄은 전형이 아니라 합계로 읽고, 그 값으로 전형 합을 대조한다.
- 표마다 자기 '총계' 줄과 모집단위 합을 대조한다.
"""
import datetime as dt
import html
import itertools
import re

# ------------------------------------------------------------------ 글자 다루기

TAG = re.compile(r"""<(?:"[^"]*"|'[^']*'|[^>"'])*>""")
WS = re.compile(r"\s+")
BLOCK = re.compile(r"<br\s*/?>|</(?:p|div|li|tr|h[1-6])\s*>", re.I)


def decode(raw, ctype=""):
    m = re.search(rb'charset=["\']?\s*([\w-]+)', raw[:4000], re.I)
    cands = []
    if m:
        cands.append(m.group(1).decode("ascii", "ignore"))
    m2 = re.search(r'charset=([\w-]+)', ctype or "", re.I)
    if m2:
        cands.append(m2.group(1))
    for enc in cands + ["utf-8", "cp949"]:
        try:
            return raw.decode("cp949" if enc.lower() in ("euc-kr", "ks_c_5601-1987") else enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "ignore")


CIRCLED = str.maketrans({"㉮": "가", "㉯": "나", "㉰": "다", "\xa0": " ", "\u3000": " ", "\u200b": None, "\ufeff": None})


def text_of(fragment):
    s = TAG.sub(" ", fragment or "")
    s = html.unescape(s).translate(CIRCLED)
    return WS.sub(" ", s).strip()


def cell_text(fragment):
    """표 칸의 글자. 줄바꿈(<br>)은 남겨 모집단위 이름 뒤에 붙은 설명을 나눌 수 있게 한다"""
    s = BLOCK.sub("\n", fragment)
    s = TAG.sub(" ", s)
    s = html.unescape(s).translate(CIRCLED)
    lines = [WS.sub(" ", ln).strip() for ln in s.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def flat(s):
    return (s or "").replace("\n", " ").strip()


def squash(s):
    return re.sub(r"\s+", "", s or "")


def strip_noise(doc):
    doc = re.sub(r"<!--.*?-->", "", doc, flags=re.S)
    return re.sub(r"<(script|style|noscript)\b.*?</\1>", "", doc, flags=re.S | re.I)


# ------------------------------------------------------------------ 표

# 따옴표는 '=' 바로 뒤에 온 것만 속성값으로 본다(짝이 없는 따옴표 때문에 칸이 밀리는 화면이 있음)
CELL = re.compile(r"""<t([hd])\b((?:=\s*"[^"]*"|=\s*'[^']*'|=(?!\s*["'])|[^>=])*)>(.*?)</t[hd]>""", re.S | re.I)
HIDDEN = re.compile(r"display\s*:\s*none", re.I)
ROW_TAG = re.compile(r"(</tr\s*>|<tr\b[^>]*>)", re.I)


def split_rows(table_html):
    """줄 단위로 자른다. 빈 <tr></tr> 도 한 줄로 세고(rowspan 이 그만큼 내려감), 여는 <tr> 이 빠진 줄도 읽는다"""
    rows, opened, buf = [], False, ""
    for tok in ROW_TAG.split(table_html):
        if ROW_TAG.fullmatch(tok or ""):
            if opened or CELL.search(buf):
                rows.append(buf)
            opened, buf = tok[1] != "/", ""
        else:
            buf += tok
    if opened or CELL.search(buf):
        rows.append(buf)
    return rows


def table_grid(table_html):
    """rowspan·colspan 을 펼친 줄 목록 [(머리글 줄인가, [칸...], {윗줄에서 이어진 칸 번호})]"""
    grid, pending = [], {}
    for r in split_rows(table_html):
        cells = [c for c in CELL.findall(r) if not HIDDEN.search(c[1])]
        if not cells:
            for c in list(pending):
                if pending[c][1] <= 1:
                    del pending[c]
                else:
                    pending[c][1] -= 1
            continue
        out, spanned, col = [], set(), 0

        def flush():
            nonlocal col
            while col in pending:
                txt, rem = pending[col]
                out.append(txt)
                spanned.add(col)
                if rem <= 1:
                    del pending[col]
                else:
                    pending[col][1] = rem - 1
                col += 1

        for kind, attrs, inner in cells:
            flush()
            rs = re.search(r"rowspan\s*=\s*[\"']?\s*(\d+)", attrs, re.I)
            cs = re.search(r"colspan\s*=\s*[\"']?\s*(\d+)", attrs, re.I)
            rs = int(rs.group(1)) if rs else 1
            cs = int(cs.group(1)) if cs else 1
            txt = cell_text(inner)
            for _ in range(max(cs, 1)):
                out.append(txt)
                if rs > 1:
                    pending[col] = [txt, rs - 1]
                col += 1
        flush()
        grid.append((all(k.lower() == "h" for k, _, _ in cells), out, spanned))
    return grid


# ------------------------------------------------------------------ 숫자

def num(s):
    """'1,264' → 1264, '10명' → 10, '(1)' → 1. '1이내'·'○' 처럼 수로 볼 수 없으면 None"""
    s = squash(s).replace(",", "")
    m = re.fullmatch(r"\(?(-?\d+)\)?(?:명)?", s)
    return int(m.group(1)) if m else None


def ratio_of(s):
    s = flat(s)
    if not s:
        return None
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*[:：]", s) or re.search(r"1\s*[:：]\s*(\d[\d,]*(?:\.\d+)?)", s) \
        or re.fullmatch(r"(\d[\d,]*(?:\.\d+)?)", s)
    return float(m.group(1).replace(",", "")) if m else None


def divide(app, quota):
    return round(app / quota + 1e-9, 2) if quota and app is not None else None


# ------------------------------------------------------------------ 군 · 정원 구분 · 합계 줄

Q = "\\[({「『“‘\"'<〈＜"
Q2 = "\\])}」』”’\"'>〉＞"
GUN_RE = re.compile(r"\[?\s*(?:정시\s*(?:모집)?\s*)?(?:[%s]\s*|(?<![가-힣]))(가|나|다)\s*[%s]?\s*군(?![가-힣])\s*[%s]?" % (Q, Q2, Q2))
GUNS_RE = re.compile(r"[가나다]\s*군?\s*[,/·ㆍ]\s*[가나다]\s*군?(?:\s*[,/·ㆍ]\s*[가나다])?\s*군")      # '가,나,다군 통합'
GUN_CELL = re.compile(r"[%s]?(?:정시)?(?:모집)?[%s]?(가|나|다)[%s]?군?[%s]?(?:모집)?" % (Q, Q, Q2, Q2))
GUN_PAREN = re.compile(r"정시(?:모집)?\s*[%s]\s*(가|나|다)\s*[%s]" % (Q, Q2))
GROUP_RE = re.compile(r"[%s]?\s*정원\s*\(?\s*(내|외)\s*\)?\s*[%s]?" % (Q, Q2))
SUM_WORD = re.compile(r"(?:.*(?:소계|합계|총계)|.*캠퍼스계|계|총|합|총원|전체|전체경쟁률|총모집인원|전체계)")


def gun_of(s):
    s = GUNS_RE.sub(" ", flat(s))
    m = GUN_RE.search(s) or GUN_PAREN.search(s)
    return m.group(1) if m else ""


def group_of(s):
    s = flat(s)
    if re.search(r"내\s*[/·,ㆍ]\s*(?:정원\s*)?외", s):
        return ""
    m = GROUP_RE.search(s)
    return "정원" + m.group(1) if m else ""


def is_sum(s):
    """합계를 적은 줄인가. '총계', '가군 소계', '죽전캠퍼스 계', '정원내 합계 (30)' 따위"""
    k = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "", squash(s))
    k = re.sub(r"[\d,.:()\[\]]", "", k)
    return bool(k) and bool(SUM_WORD.fullmatch(k))


def sum_level(s):
    """0: 표 전체 합계, 1: 일부(소계)"""
    k = squash(s)
    return 1 if ("소계" in k or "캠퍼스계" in k) else 0


CAMPUS_RE = re.compile(r"([가-힣A-Za-z]+)\s*(?:교정|캠퍼스)")
HEAD_TAIL = re.compile(r"\s*(?:원서\s*접수\s*)?(?:최종\s*)?경쟁률\s*(?:현황)?\s*(?:보기|표)?\s*")


def split_title(s):
    """'가군 수능위주 정원내 경쟁률 현황 수능100% [국/영…]' → (앞부분, 뒷부분)"""
    s = flat(s)
    m = HEAD_TAIL.search(s)
    return (s[:m.start()], s[m.end():]) if m and m.start() > 0 else (s, "")


HOW_TAIL = re.compile(r"\s*(?:[-:]\s*)?※.*$|\s*[\[(][^\[\]()]*(?:%|미응시|면접없음)[^\[\]]*[\])]\s*$")


def split_how(s):
    """'수능(일반전형) ※ 수능 미응시자도 지원 가능' → ('수능(일반전형)', '수능 미응시자도 지원 가능')"""
    s, how = flat(s), []
    for _ in range(3):
        m = HOW_TAIL.search(s)
        if not m or not s[:m.start()].strip():
            break
        how.insert(0, m.group(0).strip(" -:※[]()"))
        s = s[:m.start()].strip()
    return s, " ".join(how)


def clean_name(s):
    """전형 이름에서 군·정원 구분·'경쟁률 현황' 꼬리·번호를 뺀다"""
    s = split_how(split_title(s)[0])[0]
    s = re.sub(r"^[\s\-–·•▶▷■□◆◇◎○●*※]+", "", s)
    s = re.sub(r"^\d{1,2}\s*[.)]\s*", "", s)
    s = GUNS_RE.sub(" ", s)
    s = GUN_RE.sub(" ", s)
    s = GUN_PAREN.sub(" ", s)
    s = re.sub(r"^\s*(?:20\d\d\s*학년도\s*)?(?:[가-힣]+대학교\s*)?정시\s*(?:모집)?\s*", " ", s)
    s = re.sub(r"[%s]?\s*정원\s*\(?\s*(?:내|외)\s*\)?\s*[%s]?" % (Q, Q2), " ", s)
    s = re.sub(r"\(\s*\)|\[\s*\]", " ", s)
    s = re.sub(r"\s*:\s*전\s*(?:학과|모집단위)\s*(?:\(.*\))?\s*$", "", s)
    s = re.sub(r"\s+([)\]])", r"\1", re.sub(r"([(\[])\s+", r"\1", s))
    return WS.sub(" ", s).strip(" -–·:/,")


def key(s):
    """이름 대조용: 괄호 종류·공백·기호·'전형'을 없앤다"""
    s = clean_name(s)
    s = re.sub(r"[\s·ㆍ・\-–_/,.*※:()\[\]{}「」『』<>〈〉'\"“”‘’]", "", s)
    s = s.replace("전형", "").replace("실기실적위주", "실기실적").replace("학생부위주", "학생부")
    return s.lower()


# ------------------------------------------------------------------ 화면 머리글 · 기준 시각

ASOF = [
    r"(20\d\d)\s*[-.]\s*(\d{1,2})\s*[-.]\s*(\d{1,2})\s*\.?\s*(?:\([^)]*\))?\s*(오전|오후)?\s*(\d{1,2})\s*:\s*(\d{2})",
    r"(20\d\d)\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*(?:\([^)]*\)|[월화수목금토일]요일)?\s*(오전|오후)?\s*(\d{1,2})\s*(?:시|:)\s*(\d{1,2})?\s*분?",
]


def find_asof(s, strict=False):
    for p in ASOF:
        for m in re.finditer(p, s):
            near = s[max(0, m.start() - 22):m.start()] + "|" + s[m.end():m.end() + 14]
            if strict and not re.search(r"현재|기준|현황|업데이트|갱신|최종|공개", near):
                continue
            y, mo, d, ampm, h, mi = m.groups()
            h, mi = int(h), int(mi or 0)
            if ampm == "오후" and h < 12:
                h += 12
            if ampm == "오전" and h == 12:
                h = 0
            day = 0
            if h == 24:
                h, day = 0, 1
            try:
                return (dt.datetime(int(y), int(mo), int(d), h, mi) + dt.timedelta(days=day)).strftime("%Y-%m-%dT%H:%M")
            except ValueError:
                continue
    return None


FINAL = re.compile(r"최종\s*(?:마감|경쟁률|결과|지원|발표|접수|현황)|(?:마감|경쟁률)\s*[(\[]?\s*최종|\(\s*최종\s*\)|\[\s*최종")


def page_meta(raw):
    doc = strip_noise(raw)
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
    title = text_of(m.group(1)) if m else ""
    m = re.search(r'id\s*=\s*["\']?(?:RatioTime|ID_DateStr)["\']?[^>]*>(.*?)</(?:p|span|div|label)', raw, re.S | re.I)
    rtime = text_of(m.group(1)) if m else ""
    plain = text_of(doc)
    m = re.search(r'<p[^>]*class\s*=\s*["\']tit["\'][^>]*>(.*?)</p>', raw, re.S | re.I)
    tit = text_of(m.group(1)) if m else ""
    head = " ".join([tit, title, plain[:1500]])
    # 학년도와 모집 시기: 제목 자리 → 본문에서 처음 나온 곳
    year = season = None
    for part in (tit, title, plain):
        m = re.search(r"(20\d\d)\s*학년도", part)
        if m and year is None:
            year = int(m.group(1))
        m = re.search(r"(정시|수시|추가|편입|재외국민)", part)
        if m and season is None:
            season = m.group(1)
        if year and season:
            break
    asof = find_asof(rtime) or find_asof(plain, strict=True)
    body = re.sub(r"최종\s*(?:경쟁률|결과|현황)[^.※□*]{0,40}?(?:예정|이후|공지합니다|발표합니다|공개합니다|게시합니다)", " ", plain[:4000])
    final = bool(FINAL.search(rtime) or (not asof_like(rtime) and FINAL.search(body)))
    return {"title": (tit or title)[:80], "pageTitle": title[:80], "year": year, "season": season,
            "asOf": asof, "final": final, "timeText": rtime[:60], "head": head[:200], "until": show_until(plain[:6000])}


def asof_like(s):
    return bool(re.search(r"\d{1,2}\s*(?::|시)", s or ""))


UNTIL = re.compile(r"경쟁률\s*(?:현황|정보)?\s*(?:서비스|공개|제공|공지|안내|게시)?[은는이가]?[^□※*￭]{0,60}?(?:(?:(20\d\d)\s*[년.]\s*)?(\d{1,2})\s*[월.]\s*(\d{1,2})\s*일?\s*\.?\s*(?:\([^)]*\))*\s*|마감일?[^0-9]{0,12})"
                   r"(오전|오후)?\s*(\d{1,2})\s*(?::|시)\s*(\d{2})?\s*분?\s*시?\s*까지")


def show_until(s):
    """마감 전에 경쟁률 공개를 멈추는 시각('경쟁률 서비스는 12월 31일(수) 16:00까지 제공합니다') → 'MM-DDTHH:MM' 또는 'THH:MM'"""
    m = UNTIL.search(s)
    if not m:
        return None
    _y, mo, d, ampm, h, mi = m.groups()
    h = int(h) + (12 if ampm == "오후" and int(h) < 12 else 0)
    if h > 24:
        return None
    return ("%02d-%02d" % (int(mo), int(d)) if mo else "") + "T%02d:%02d" % (h, int(mi or 0))


# ------------------------------------------------------------------ 표 머리글

def header_map(hdr):
    h = [squash(x) for x in hdr]

    def pick(pred):
        return [i for i, x in enumerate(h) if pred(x)]
    q = pick(lambda x: ("모집인원" in x and "최대" not in x) or x in ("모집", "모집정원", "정원", "선발인원", "입학정원"))
    a = pick(lambda x: "지원인원" in x or "지원자" in x or x in ("지원", "지원현황", "접수인원", "지원수"))
    r = pick(lambda x: "경쟁률" in x)
    if not a:
        return None
    first = min(q[:1] + a[:1])
    lab = [i for i in range(len(h)) if i < first]           # 숫자 앞의 이름 칸만 본다
    unit = [i for i in lab if "모집단위" in h[i]]
    if not q and not unit:                                   # 지원인원만 적은 표는 모집단위 표일 때만 쓴다
        return None
    drop = [i for i in lab if "모집단위" not in h[i]
            and re.search(r"소개|진로|홈페이지|안내|비고|요소|비율|방법|교과목", h[i])]
    typ = [i for i in lab if i not in drop and (h[i] in ("전형", "전형유형", "전형구분", "전형종류", "모집전형") or h[i].endswith("전형명"))]
    camp = [i for i in lab if "캠퍼스" in h[i] and i not in unit]
    dept = [i for i in lab if i not in drop + typ + unit + camp and re.search(r"학과|학부|전공", h[i])]
    if not unit and dept:
        unit = [dept[-1]]
    major = [i for i in dept if unit and i > unit[-1]]       # '모집단위 | 전공' 처럼 뒤에 붙은 세부 칸
    coll = [i for i in lab if i not in unit + typ + drop + camp + major and re.search(r"대학|단과|학부|계열", h[i])]
    how = [i for i in lab if re.search(r"요소|전형방법|비율", h[i])]
    return {"quota": q[0] if q else None, "app": a[0], "ratio": r[0] if r else None, "unit": unit, "major": major, "type": typ,
            "college": coll, "how": how, "drop": drop, "labels": lab, "campus": camp, "limit": pick(lambda x: "최대" in x), "hdr": h}


CAMPUS_CELL = re.compile(r"(.*?(?:캠퍼스|교정))\s*(?:\[[^\]]*\]|\([^)]*\))?\s*/?\s*(정원\s*\(?[내외]\)?)?")


def split_labels(row, hm):
    """이름 칸을 값으로 가려 (군, 정원 구분, 캠퍼스, 합계 이름, 나머지 이름들)로 나눈다"""
    gun = group = campus = total = ""
    rest = []
    for i in hm["labels"]:
        if i >= len(row) or i in hm["drop"]:
            continue
        v = flat(row[i])
        if not v or v in ("-", "·"):
            continue
        if is_sum(v):
            total = total or v
            continue
        name_cell = i in hm["unit"] or i in hm["type"] or i in hm["major"]
        if not name_cell:
            g = GUN_CELL.fullmatch(squash(v))
            if g:
                gun = gun or g.group(1)
                continue
            m = CAMPUS_CELL.fullmatch(v)
            if m or i in hm["campus"]:
                campus = campus or (m.group(1).strip() if m else v)
                group = group or (group_of(m.group(2) or "") if m else "")
                continue
        if GROUP_RE.fullmatch(v) or (not name_cell and re.fullmatch(r"정원\s*[내외]\s*\([^()]*\)", v)):
            group = group or group_of(v)          # '정원내', '정원내(수능위주)'
            continue
        rest.append((i, v))
    if total:
        gun, group = gun or gun_of(total), group or group_of(total)
        m = CAMPUS_RE.search(total)
        campus = campus or (m.group(0) if m else "")
    return gun, group, campus, total, rest


# ------------------------------------------------------------------ 제목과 표 훑기

SEQ = re.compile(
    r"(<(h[1-6])\b[^>]*>(.*?)</h[1-6]>|<(caption)\b[^>]*>(.*?)</caption>|<(strong|b)\b[^>]*>(.*?)</(?:strong|b)>"
    r"|<table\b[^>]*>(?:(?!<table\b).)*?</table>)", re.S | re.I)


TYPE_WORD = re.compile(r"일반|특별|농어촌|농·어촌|기회|지역인재|수능|실기|성인학습|만학도|평생학습|재직자|특성화고|기초생활|외국인|특수교육")


def looks_like_title(s):
    s = flat(s)
    if not s or len(s) > 110 or s.startswith(("※", "□", "◆", "- ")) or s.endswith(("니다.", "바랍니다", "니다", "바람")):
        return False
    return bool("경쟁률" in s or "전형" in s or gun_of(s) or GROUP_RE.fullmatch(s)
                or TYPE_WORD.search(s))


def tables_of(doc):
    """제목과 표를 문서 순서대로 훑어 [(제목 묶음, 머리글, 줄 목록)]을 낸다"""
    stack, out = [], []

    def push(level, text):
        text = flat(text)
        if not text or len(text) > 160 or text.startswith("※"):
            return
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, text))

    last = 0
    for m in SEQ.finditer(doc):
        tok = m.group(0)
        lead, last = doc[last:m.start()], m.end()
        if not tok[:6].lower().startswith("<table"):
            if m.group(2):
                push(int(m.group(2)[1]), text_of(m.group(3)))
            elif m.group(4):
                push(7, text_of(m.group(5)))
            else:
                t = text_of(m.group(7))
                if 2 <= len(t) <= 80 and looks_like_title(t):
                    push(6, t)
            continue
        grid = table_grid(tok)
        if not grid:
            continue
        cap = re.search(r"<caption\b[^>]*>(.*?)</caption>", tok, re.S | re.I)
        if cap and looks_like_title(text_of(cap.group(1))):
            push(7, text_of(cap.group(1)))
        inner = re.search(r"<h([1-6])\b[^>]*>(.*?)</h\1>", tok, re.S | re.I)
        lead = text_of(lead[-600:]) if len(lead) < 3000 else ""
        if 2 <= len(lead) <= 30 and TYPE_WORD.search(lead) and not lead.startswith("※") and not re.search(r"[.!?]|바로가기|현황보기", lead):
            push(6, lead)
        hm, start = None, 0
        for n, (_h, row, _sp) in enumerate(grid[:4]):
            hm = header_map(row)
            if hm:
                start = n + 1
                break
        if hm is None:
            cells = [flat(c) for _, r, _ in grid for c in r if flat(c)]
            if len(grid) <= 2 and cells and looks_like_title(cells[0]):
                push(int(inner.group(1)) if inner else 6, cells[0])
            continue
        for _h, row, _sp in grid[:start - 1]:                 # 머리글 위에 붙은 제목 줄
            cells = list(dict.fromkeys(flat(c) for c in row if flat(c)))
            if len(cells) == 1 and looks_like_title(cells[0]):
                push(6, cells[0])
        body, title2 = [], ""
        for is_h, row, sp in grid[start:]:
            if is_h and header_map(row):
                continue
            cells = list(dict.fromkeys(flat(c) for c in row if flat(c)))
            if not body and len(cells) == 1 and num(cells[0]) is None:      # 머리글 아래에 제목 줄이 있는 표
                if looks_like_title(cells[0]):
                    title2 = cells[0]
                continue
            body.append((row, sp))
        while body and all(num(c) is None for c in body[0][0]) and len(set(map(squash, body[0][0])) & set(hm["hdr"])) >= 2:
            body = body[1:]                                   # 두 줄짜리 머리글의 둘째 줄
        heads = [t for _lv, t in stack] + ([title2] if title2 else [])
        many = [i for i, x in enumerate(hm["hdr"]) if x in ("모집인원", "모집")]
        if len(many) > 1 and start >= 2:                       # 전형을 가로로 늘어놓은 표: 세 칸씩 떼어 표 하나로 본다
            top = [flat(c) for c in grid[start - 2][1]]
            for n, i in enumerate(many):
                j = many[n + 1] if n + 1 < len(many) else len(hm["hdr"])
                app = [x for x in range(i, j) if "지원" in hm["hdr"][x]]
                rat = [x for x in range(i, j) if "경쟁률" in hm["hdr"][x]]
                if app and i < len(top) and looks_like_title(top[i]):
                    out.append((heads[:-1] + [top[i]], dict(hm, quota=i, app=app[0], ratio=rat[0] if rat else None), body))
            continue
        out.append((heads, hm, body))
    return out


# ------------------------------------------------------------------ 표 → 전형·모집단위

def read_rows(hm, body, is_unit):
    """표의 줄을 (기록들, 합계 줄들)로 읽는다"""
    rows, subs = [], []
    need = max(x for x in (hm["quota"], hm["app"]) if x is not None)
    for row, sp in body:
        if len(row) <= need:
            continue
        qtext = flat(row[hm["quota"]]) if hm["quota"] is not None else ""
        quota, app = num(qtext), num(row[hm["app"]])
        ratio = ratio_of(row[hm["ratio"]]) if hm["ratio"] is not None and hm["ratio"] < len(row) else None
        gun, group, campus, total, rest = split_labels(row, hm)
        if quota is None and app is None:
            continue
        rec = {"gun": gun, "group": group, "campus": campus, "quota": quota, "app": app, "ratio": ratio}
        names = [v for _i, v in rest]
        if total:
            rec["label"], rec["level"], rec["upto"] = total, sum_level(total), len(rows)
            rec["part"] = " ".join(names)
            subs.append(rec)
            continue
        if not names or (not is_unit and not any(clean_name(v) for v in names)):
            rec["label"] = " ".join(x for x in (campus, gun and gun + "군", group) if x)      # '정원내'·'가군'만 적힌 합계표
            rec["level"], rec["upto"], rec["part"] = 2, len(rows), ""
            subs.append(rec)
            continue
        qspan = hm["quota"] is not None and hm["quota"] in sp
        aspan = hm["app"] in sp
        if is_unit and qspan and aspan and rows:              # 모집인원과 지원인원을 함께 쓰는 여러 모집단위 → 한 줄로 묶는다
            last = rows[-1]
            name = unit_name(row, hm) or names[-1]
            top = upper_unit(row, hm)
            if top and name.startswith(top + " "):
                name = name[len(top):].strip()
            if name not in last["parts"]:
                last["parts"].append(name)
                last["unit"] = ", ".join(last["parts"])
            continue
        rec["shared"] = qspan                                 # 모집인원 한 칸을 여러 모집단위가 함께 쓰는 표
        if quota is None and qtext and qtext not in ("-", "·"):
            rec["limit"] = qtext[:20]                         # '1이내', '제한없음' 처럼 수가 아닌 모집인원
        elif hm["limit"] and hm["limit"][0] < len(row) and flat(row[hm["limit"][0]]):
            rec["limit"] = flat(row[hm["limit"][0]])[:20]
        tcell = " ".join(dict.fromkeys(v for i, v in rest if i in hm["type"]))
        rec["how"] = " ".join(dict.fromkeys(flat(row[i]) for i in hm["how"] if i < len(row) and flat(row[i])))
        if is_unit:
            rec["unit"] = unit_name(row, hm) or names[-1]
            rec["parts"] = [rec["unit"]]
            note = [row[i].split("\n", 1)[1] for i in hm["unit"][:1] if i < len(row) and "\n" in row[i]]
            if note:
                rec["memo"] = flat(note[0])[:80]
            rec["college"] = " ".join(dict.fromkeys(v for i, v in rest if i in hm["college"] and v != rec["unit"]))
            top = upper_unit(row, hm)
            if top and rec["unit"].startswith(top + " "):
                rec["unit"] = rec["unit"][len(top):].strip()
                rec["college"] = rec["college"] or top
            rec["type"] = tcell
        else:
            rec["name"] = tcell or names[-1]
            if not tcell and len(names) > 1:
                rec["kind"] = names[0]
        rows.append(rec)
    return rows, subs


def unit_name(row, hm):
    got = []
    for i in hm["unit"] + hm["major"]:
        if i < len(row):
            v = clean_unit(row[i].split("\n")[0])
            if v and v != "-" and v not in got:
                got.append(v)
    if len(got) > 1:                                          # 'RISE사업' 같은 사업 표시는 이름이 아니다
        got = [v for v in got if not re.search(r"사업$", v)] or got
    return " ".join(got)


TAGS = re.compile(r"\s*-?\s*\[\s*(?:[^\[\]]*사업|[A-Z][A-Za-z]{1,9}|KAI|스마트|취업연계|초거대\s*AI|RISE|반도체|전일제|신설|계열|교직|사범|인증|[^\[\]]*(?:인증|교직|신설|명칭|변경|승무원)[^\[\]]*)\s*\]")
MARK = re.compile(r"\s*[\[(]?\s*(?:교직|교직\s*이수(?:\s*가능)?|교직\s*과정(?:\s*설치)?|사범)\s*[\])]?\s*$")


def clean_unit(v):
    """모집단위 이름 뒤에 붙은 교직·인증 표시를 뗀다"""
    v = flat(v)
    v = TAGS.sub("", v) or v
    v = re.sub(r"\s+(?:보건의료정보관리교육\s*(?:평가[·ㆍ]?)?\s*인증|간호교육인증|신설|전공자율선택제)$", "", v)
    if MARK.search(v) and MARK.sub("", v):
        v = MARK.sub("", v)
    return v.strip()


def upper_unit(row, hm):
    """모집단위 칸이 둘로 나뉘어 앞이 단과대학·계열, 뒤가 학과·학부일 때 앞의 이름"""
    got = [clean_unit(row[i].split("\n")[0]) for i in hm["unit"] if i < len(row)]
    got = [v for v in dict.fromkeys(got) if v and v != "-"]
    if len(got) < 2 or not re.search(r"(대학|계열|통합모집단위|학부)$", got[0]):
        return ""
    if got[0].endswith("학부") and not re.search(r"(학과|학부|과)(\(|$)", got[1]):
        return ""
    return got[0]


def qsum(rows):
    return sum(x["quota"] or 0 for x in rows if not x.get("shared"))


def asum(rows):
    return sum(x["app"] or 0 for x in rows)


def table_total(rows, subs):
    """표 끝의 총계 줄과 대조해 (합계, 맞는가) — 합계 줄이 없으면 (None, None)"""
    tops = [s for s in subs if s["level"] == 0 and s["upto"] == len(rows)] or [s for s in subs if s["level"] == 0]
    lows = [s for s in subs if s["level"] == 1]
    if not tops and lows and lows[-1]["upto"] == len(rows):
        tops = lows if len(lows) == 1 or asum(lows) == asum(rows) else []
    if not tops or not rows:
        return None, None
    q, a = qsum(rows), asum(rows)
    cand = [(s["quota"], s["app"], s["ratio"]) for s in reversed(tops)]
    if len(tops) > 1:                                         # 계열마다 총계를 따로 적은 표
        cand.append((sum(s["quota"] or 0 for s in tops), asum(tops), None))
    soft = any(x.get("limit") or x.get("shared") or x["quota"] is None for x in rows)
    same_q = {x["quota"] for x in rows}
    for cq, ca, cr in cand:
        if (ca or 0) != a:
            continue
        if (cq or 0) == q or soft:
            return {"quota": cq, "app": ca, "ratio": cr}, True
        # 모집단위마다 전형 총원을 되풀이해 적은 표 → 함께 쓰는 모집인원으로 본다
        parts = {s["quota"] for s in tops}
        if same_q <= parts and len(rows) > 1:
            for x in rows:
                x["shared"] = True
            return {"quota": cq, "app": ca, "ratio": cr}, True
    return {"quota": cand[0][0], "app": cand[0][1], "ratio": cand[0][2]}, False


SUMMARY_TITLE = re.compile(r"(단과대학|대학|캠퍼스|계열|학부|지역)별")


def parse_page(raw):
    meta = page_meta(raw)
    doc = strip_noise(raw)
    typerows, sections, sums, notes = [], [], [], []
    n_ok = n_all = 0
    for tno, (heads, hm, body) in enumerate(tables_of(doc)):
        title = heads[-1] if heads else ""
        before, after = split_title(title)
        h_gun = next((gun_of(h) for h in reversed(heads) if gun_of(h)), "")
        h_group = next((group_of(h) for h in reversed(heads) if group_of(h)), "")
        is_unit = bool(hm["unit"])
        rows, subs = read_rows(hm, body, is_unit)
        whole, ok = table_total(rows, subs)
        if ok is not None:
            n_all += 1
            n_ok += ok
            if not ok:
                notes.append("표 '%s': 줄 합 %d/%d, 총계 %s/%s" % (title[:36], qsum(rows), asum(rows), whole["quota"], whole["app"]))
        if not is_unit:
            sums += subs
        if not rows:
            continue
        if not is_unit:
            lab = [hm["hdr"][i] for i in hm["labels"] if i not in hm["drop"]]
            if not hm["type"] and (SUMMARY_TITLE.search(squash(before)) or (lab and all(re.search(r"대학|캠퍼스|계열", x) for x in lab))):
                continue                                      # 단과대학별·캠퍼스별 합계표
            for x in rows:
                x["gun"] = x["gun"] or gun_of(x["name"]) or h_gun
                x["group"] = x["group"] or group_of(x["name"]) or h_group
                x["table"] = tno
                typerows.append(x)
            continue
        # 한 모집단위 표에 여러 군·전형이 섞여 있으면 나눈다
        order = {}
        for x in rows:
            order.setdefault((x["gun"] or gun_of(x["type"]) or h_gun, x["group"] or group_of(x["type"]) or h_group, x["type"]), []).append(x)
        for (gun, group, typ), part in order.items():
            sections.append({"gun": gun, "group": group, "type": typ, "title": before or title, "how": after, "heads": heads, "rows": part,
                             "sum": (whole["quota"], whole["app"]) if ok and len(order) == 1 else (qsum(part), asum(part)), "no": len(sections)})

    types = merge_types(typerows)
    units = link_sections(types, sections, notes)
    n_type = [sum(1 for t in types if t.get("_n")), sum(1 for t in types if t.pop("_ok", False))]
    for t in types:
        t.pop("_n", None)
        raw_name = t.pop("rawName")
        t["how"] = clean_how(t.get("how") or split_how(split_title(raw_name)[0])[1])
        name = clean_name(raw_name)
        camp = CAMPUS_RE.match(name)
        if camp:                                              # '죽전캠퍼스 가군 [수능위주] …' → 캠퍼스는 따로 둔다
            t["campus"] = t["campus"] or camp.group(0)
            name = name[camp.end():].strip()
        t["name"] = name or t.get("kind") or ""
        if t["ratio"] is None:
            t["ratio"] = divide(t["app"], t["quota"])
    total, state = page_total(types, sums, notes)
    res = dict(meta)
    res.update({"total": total, "types": types, "units": units,
                "check": {"total": state, "tables": [n_ok, n_all], "types": n_type[::-1], "notes": notes[:12]}})
    return res


def clean_how(s):
    s = re.sub(r"\[?\s*☞?[^\[\]]*바로가기[^\[\]]*\]?", " ", flat(s))
    s = WS.sub(" ", re.sub(r"경쟁률\s*현황", " ", s)).strip(" -·:※[]()")
    return s[:70]


def merge_types(rows):
    """전형표가 여럿이면(정원내·정원외·전체) 같은 전형을 하나로 합친다"""
    out, seen = [], {}
    for x in rows:
        base = (x["gun"], squash(x["campus"]).replace("캠퍼스", ""), key(x["name"]), x["quota"], x["app"])
        hit = seen.get(base)
        if hit is not None and hit["_table"] != x["table"]:
            for k in ("group", "campus", "how"):
                hit[k] = hit[k] or x.get(k, "")
            continue
        t = {"gun": x["gun"], "group": x["group"], "campus": x["campus"], "rawName": x["name"], "how": x.get("how", ""),
             "quota": x["quota"], "app": x["app"], "ratio": x["ratio"], "_table": x["table"]}
        for k in ("kind", "limit"):
            if x.get(k):
                t[k] = x[k]
        out.append(t)
        seen[base] = t
    for t in out:
        t.pop("_table")
    return out


def name_score(s, t):
    """모집단위 표(s)와 전형 줄(t)의 이름이 얼마나 같은가. 군·정원 구분이 어긋나면 -1"""
    if s["gun"] and t["gun"] and s["gun"] != t["gun"]:
        return -1
    if s["group"] and t["group"] and s["group"] != t["group"]:
        return -1
    kt = key(t["rawName"])
    ks = [k for k in (key(s["type"]), key(s["title"]), key(s["title"] + " " + s["type"])) if k]
    camp = squash(t["campus"]).replace("캠퍼스", "")
    bonus = 0
    if camp:
        here = squash(" ".join(s["heads"]) + " " + " ".join({x["campus"] for x in s["rows"]}))
        if camp in here:
            bonus = 1
            ks += [k.replace(camp.lower() + "캠퍼스", "") for k in ks]
        elif "캠퍼스" in here:
            return -1
    if s["gun"] and s["gun"] == t["gun"]:
        bonus += 1
    if kt and kt in ks:
        return 6 + bonus
    if kt and any(kt in k or k in kt for k in ks if len(k) > 1):
        return 4 + bonus
    how = key(t.get("how") or "")
    if how and any(how in k or k in how for k in ks if len(k) > 1):
        return 2 + bonus
    return bonus


def link_sections(types, sections, notes):
    """모집단위 표를 전형 줄에 잇는다: 합계와 이름이 함께 맞는 것 → 여러 줄의 합이 맞는 것 → 이름만 맞는 것 순서"""
    link, used = {}, set()
    pairs = []
    for s in sections:
        for i, t in enumerate(types):
            n = name_score(s, t)
            if n < 0:
                continue
            if (t["quota"], t["app"]) == s["sum"]:
                n += 6
            elif t["app"] == s["sum"][1] and t["app"]:
                n += 3
            pairs.append((n, -abs(s["no"] - i), s["no"], i))
    pairs.sort(reverse=True)
    for n, _d, si, i in pairs:                                # 1) 합계가 같고 이름도 통하는 짝
        if n >= 7 and si not in link and i not in used and types[i]["app"] == sections[si]["sum"][1]:
            link[si] = [i]
            used.add(i)

    def near(si, i, floor=4):
        return name_score(sections[si], types[i]) >= floor

    for s in sections:                                        # 2) 표 하나 = 전형 여러 줄(캠퍼스별·계열별로 나눠 적은 전형표)
        if s["no"] in link:
            continue
        cand = [i for i in range(len(types)) if i not in used and near(s["no"], i)]
        pick = subset(cand, lambda c: (sum(types[i]["quota"] or 0 for i in c), sum(types[i]["app"] or 0 for i in c)) == s["sum"])
        if pick:
            link[s["no"]] = pick
            used.update(pick)
    for i, t in enumerate(types):                             # 3) 전형 한 줄 = 표 여러 개(군별·단과대학별로 나눈 표)
        if i in used:
            continue
        cand = [s["no"] for s in sections if s["no"] not in link and near(s["no"], i)]
        pick = subset(cand, lambda c: sum(sections[x]["sum"][1] or 0 for x in c) == (t["app"] or 0)
                      and sum(sections[x]["sum"][0] or 0 for x in c) == (t["quota"] or 0))
        if pick:
            guns = [sections[x]["gun"] for x in pick]
            used.add(i)
            if not t["gun"] and len(set(guns)) > 1:           # 군을 적지 않은 전형 줄을 군별로 나눈다
                for n, x in enumerate(pick):
                    q, a = sections[x]["sum"]
                    if n == 0:
                        t.update(gun=guns[0], quota=q, app=a, ratio=divide(a, q))
                        link[x] = [i]
                    else:
                        types.append(dict(t, gun=guns[n], quota=q, app=a, ratio=divide(a, q)))
                        used.add(len(types) - 1)
                        link[x] = [len(types) - 1]
            else:
                for x in pick:
                    link[x] = [i]
    for n, _d, si, i in pairs:                                # 4) 이름만 같은 짝(합계가 어긋난 채로 적힌 화면)
        if n >= 6 and si not in link and i not in used and near(si, i, 6):
            link[si] = [i]
            used.add(i)
            notes.append("전형 '%s' %s/%s, 모집단위 합 %s/%s" % (flat(types[i]["rawName"])[:30], types[i]["quota"], types[i]["app"], *sections[si]["sum"]))

    units = []
    for s in sections:
        q, a = s["sum"]
        got = link.get(s["no"])
        if not got:                                           # 전형표에 없는 표(전형표가 없는 화면이거나 따로 적은 전형)
            types.append({"gun": s["gun"], "group": s["group"], "campus": "", "rawName": s["type"] or s["title"], "how": s["rows"][0].get("how") or s["how"],
                          "quota": q, "app": a, "ratio": divide(a, q), "own": True, "_ok": True})
            got = [len(types) - 1]
        split = {}
        if len(got) > 1:                                      # 캠퍼스별 전형 줄이면 모집단위도 캠퍼스로 나눠 잇는다
            for i in got:
                camp = squash(types[i]["campus"]).replace("캠퍼스", "")
                for x in s["rows"]:
                    if camp and camp in squash(x["campus"]):
                        split[id(x)] = i
        for i in got:
            t = types[i]
            t["_n"] = True
            t["gun"], t["group"] = t["gun"] or s["gun"], t["group"] or s["group"]
            t["how"] = t.get("how") or s["rows"][0].get("how") or s["how"]
            if t["app"] == a or len(got) > 1 or sum(1 for v in link.values() if v == [i]) > 1:
                t["_ok"] = True
        prev = None
        for x in s["rows"]:
            u = {"t": split.get(id(x), got[0]), "college": x["college"], "unit": x["unit"], "quota": x["quota"], "app": x["app"], "ratio": x["ratio"]}
            for k in ("campus", "limit", "memo"):
                if x.get(k):
                    u[k] = x[k]
            if x.get("shared"):
                u["shared"] = True
                if prev is not None:
                    prev["shared"] = True
            if u["ratio"] is None and not u.get("shared"):
                u["ratio"] = divide(u["app"], u["quota"])
            units.append(u)
            prev = u
    return units


def subset(cand, ok):
    """후보 가운데 조건을 만족하는 묶음을 찾는다(전부 → 둘 → 셋 …). 후보가 많으면 전부만 본다"""
    if len(cand) < 2:
        return None
    if ok(cand):
        return cand
    if len(cand) <= 9:
        for n in range(2, len(cand)):
            for c in itertools.combinations(cand, n):
                if ok(c):
                    return list(c)
    return None


def page_total(types, sums, notes):
    """전형 합과 화면에 적힌 합계를 대조한다 → (합계, 상태)
    ok: 화면의 합계 줄과 같음 / part: 화면 합계에 넣지 않은 전형이 따로 있음 / none: 화면에 합계 줄이 없음 / diff: 다름"""
    if not types:
        return None, "empty"
    q, a = sum(t["quota"] or 0 for t in types), sum(t["app"] or 0 for t in types)
    base = [t for t in types if not t.get("own")]
    bq, ba = sum(t["quota"] or 0 for t in base), sum(t["app"] or 0 for t in base)
    tops = [(s["quota"] or 0, s["app"] or 0, s["ratio"]) for s in sums if s["level"] != 1]

    def both(level):
        inn = [s for s in sums if s["level"] in level and s["group"] == "정원내" and not s["gun"] and not s["campus"]]
        out = [s for s in sums if s["level"] in level and s["group"] == "정원외" and not s["gun"] and not s["campus"]]
        return [(x["quota"] or 0) + (y["quota"] or 0) for x in inn[:1] for y in out[:1]] + [(x["app"] or 0) + (y["app"] or 0) for x in inn[:1] for y in out[:1]]
    for lv in ((0, 2), (1,), (0, 1, 2)):
        b = both(lv)
        if b:
            tops.append((b[0], b[1], None))
    grand = [s for s in sums if s["level"] == 0]
    for n in range(2, len(grand) + 1):                        # 전형표마다 따로 적은 총계를 더한 값
        for c in itertools.combinations(grand, n) if len(grand) <= 6 else ():
            tops.append((sum(s["quota"] or 0 for s in c), sum(s["app"] or 0 for s in c), None))
    for cq, ca, cr in tops:
        if (cq, ca) == (q, a):
            return {"quota": q, "app": a, "ratio": cr if cr is not None else divide(a, q)}, "ok"
    for cq, ca, cr in tops:
        if base and len(base) < len(types) and (cq, ca) == (bq, ba):
            for t in types:
                if t.get("own"):
                    t["apart"] = True                         # 화면의 전체 합계에 들어 있지 않은 전형
            return {"quota": bq, "app": ba, "ratio": cr if cr is not None else divide(ba, bq)}, "part"
    if tops:
        big = max(tops, key=lambda x: x[1])
        notes.append("전형 합 %d/%d, 화면 합계 %d/%d" % (q, a, big[0], big[1]))
        return sum_known(types), "diff"
    return sum_known(types), "none"


def sum_known(types):
    """화면에 전체 합계가 없을 때 직접 더한 값. 모집인원이 정해지지 않은 전형의 지원자는 넣지 않는다"""
    known = [t for t in types if t["quota"]]
    q, a = sum(t["quota"] for t in known), sum(t["app"] or 0 for t in known)
    return {"quota": q, "app": a, "ratio": divide(a, q)}
