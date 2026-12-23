# -*- coding: utf-8 -*-
"""党委要求文本解析：把粘贴进来的党委要求自动识别成一条条「核查要求」。

识别内容：
  - 季度分组：【一季度】/ 第一季度 / 1季度
  - 条目拆分：（1）（2）/ 1. 2. / ① ②；没有编号时按 ； 。 拆句
  - 时间要求：2月4日 / 3月9日-3月15日 / 5月6-8日 / 5月29-6月4日 / 6月底前
  - 关键词：引号内专有名词 + 党建常见术语 + 去掉通用词后的短语（界面上可人工改）
"""
import re
from datetime import date

CN_NUM = {'一': 1, '二': 2, '三': 3, '四': 4, '1': 1, '2': 2, '3': 3, '4': 4}

QUARTER_RE = re.compile(
    r'[【\[（(]?\s*第?\s*([一二三四1-4])\s*季度\s*[】\])）]?\s*[:：]?')

ITEM_MARK_RE = re.compile(
    r'(?:^|\n|\s)[（(]\s*(\d{1,2})\s*[）)]'      # （1）
    r'|(?:^|\n)\s*(\d{1,2})\s*[、.．]'             # 1. / 1、
    r'|[①②③④⑤⑥⑦⑧⑨⑩]')                        # ①

# 活动类型（匹配时加分）
ACT_TYPES = [
    ('党员大会', '党员大会'),
    ('支部委员会', '支委会'), ('支委会', '支委会'),
    ('党小组会', '党小组会'),
    ('党课', '党课'),
    ('集体学习', '集体学习'), ('学习讨论', '集体学习'),
    ('组织生活会', '组织生活会'),
    ('主题实践', '主题实践'), ('主题党日', '主题实践'),
]

# 党建工作中常出现的专有说法（命中即作为关键词）
KEY_TERMS = [
    '七一勋章', '两优一先', '正确政绩观', '树立和践行正确政绩观', '政绩观',
    '劳动竞赛示范集体', '示范集体', '示范岗', '劳动竞赛',
    '科技领域风腐', '风腐', '专题整治', '整治',
    '增补党委委员', '党委委员', '纪委委员', '换届', '选举',
    '党员大课', '二十届五中全会', '五中全会', '两会', '统战', '保密',
    '实验室安全', '安全稳定', '长征', '建党', '周年', '校庆',
    '党费', '培训', '学时', '民主评议', '批评与自我批评', '主题党日',
    '三会一课', '党课', '党员大会', '支委会', '党小组会', '组织生活会',
    '集体学习', '主题实践', '入党申请人', '发展党员', '预备党员',
    '二上', '一上', '推荐提名', '提名', '推荐表',
]

# 通用词：出现在短语里就删掉（只影响关键词提取，不影响原文）
NOISE = [
    '候选人预备人选', '预备人选', '候选人', '推荐提名', '支部推荐提名', '分配名额',
    '工作方案', '工作安排', '工作要点', '工作情况', '工作总结', '工作', '方案',
    '安排', '要点', '情况', '内容', '事宜', '有关', '相关', '推荐表', '名额',
    '党支部', '支部', '学院', '全体', '全部', '按照', '根据', '围绕', '结合',
    '召开', '进行', '开展', '启动', '完成', '传达', '提交', '组织', '学习',
    '贯彻', '落实', '推荐', '酝酿', '分配', '做好', '推进', '部署', '参加',
    '举办', '抓好', '加强', '持续', '深入', '广泛', '认真', '及时', '按期',
    '确保', '形成', '报送', '上报', '印发', '下发', '通知', '要求', '配合',
    '可', '并', '且', '及', '和', '与', '的', '等', '各', '本', '该', '其',
    '将', '把', '对', '在', '于', '为', '以', '由', '向', '从', '到', '后',
    '前', '中', '内', '上', '下', '时', '或',
]

EDGE_NOISE = ['全国', '全市', '天津市', '天津大学', '教育系统', '院级', '校级']


def _clean(s):
    s = re.sub(r'\s+', ' ', (s or '')).strip()
    s = re.sub(r'^[、,，;；.。:：)）]+', '', s)
    s = re.sub(r'[;；。.，,、\s]+$', '', s)
    return s.strip()


def _split_items(body):
    """把一个季度块拆成若干条目。"""
    body = (body or '').strip()
    if not body:
        return []
    marks = list(ITEM_MARK_RE.finditer(body))
    if marks:
        segs = []
        pre = _clean(body[:marks[0].start()])
        if len(pre) >= 6:
            segs.append(pre)
        for i, m in enumerate(marks):
            s = m.end()
            e = marks[i + 1].start() if i + 1 < len(marks) else len(body)
            segs.append(body[s:e])
        return segs
    return re.split(r'[；;。\n]+', body)


def _mk(year, m, d):
    try:
        return date(year, m, d)
    except ValueError:
        return None


def _month_end(year, m):
    import calendar
    return date(year, m, calendar.monthrange(year, m)[1])


def _extract_dates(text, year):
    """返回 (开始日期, 结束日期, 原文里的时间表述)。"""
    t = text.replace('－', '-').replace('—', '-').replace('–', '-')
    t = t.replace('～', '-').replace('~', '-').replace('至', '-').replace('到', '-')

    # 1) 3月9日-3月15日
    m = re.search(r'(20\d{2})?年?(\d{1,2})月(\d{1,2})日?\s*-\s*(20\d{2})?年?(\d{1,2})月(\d{1,2})日', t)
    if m:
        y1 = int(m.group(1)) if m.group(1) else year
        y2 = int(m.group(4)) if m.group(4) else y1
        s = _mk(y1, int(m.group(2)), int(m.group(3)))
        e = _mk(y2, int(m.group(5)), int(m.group(6)))
        if s and e:
            return s, e, m.group(0)
    # 2) 5月6-8日
    m = re.search(r'(20\d{2})?年?(\d{1,2})月(\d{1,2})日?\s*-\s*(\d{1,2})日', t)
    if m:
        y1 = int(m.group(1)) if m.group(1) else year
        s = _mk(y1, int(m.group(2)), int(m.group(3)))
        e = _mk(y1, int(m.group(2)), int(m.group(4)))
        if s and e:
            return s, e, m.group(0)
    # 3) 2月4日
    m = re.search(r'(20\d{2})?年?(\d{1,2})月(\d{1,2})日', t)
    if m:
        y1 = int(m.group(1)) if m.group(1) else year
        d = _mk(y1, int(m.group(2)), int(m.group(3)))
        if d:
            return d, d, m.group(0)
    # 4) 6月底前 / 6月底
    m = re.search(r'(20\d{2})?年?(\d{1,2})月\s*底\s*前?', t)
    if m:
        y1 = int(m.group(1)) if m.group(1) else year
        mo = int(m.group(2))
        if 1 <= mo <= 12:
            return date(y1, mo, 1), _month_end(y1, mo), m.group(0)
    # 5) 只有月份：3月
    m = re.search(r'(20\d{2})?年?(\d{1,2})\s*月', t)
    if m:
        y1 = int(m.group(1)) if m.group(1) else year
        mo = int(m.group(2))
        if 1 <= mo <= 12:
            return date(y1, mo, 1), _month_end(y1, mo), m.group(0)
    return None, None, ''


def strip_dates(text):
    """把时间表述从文本里去掉（先区间、后单日、再月份）。"""
    t = text
    t = re.sub(r'(20\d{2})?年?\s*\d{1,2}\s*月\s*\d{1,2}\s*日?\s*[-—–~～至到]\s*'
               r'(20\d{2})?年?\s*\d{1,2}\s*月\s*\d{1,2}\s*日?', ' ', t)
    t = re.sub(r'(20\d{2})?年?\s*\d{1,2}\s*月\s*\d{1,2}\s*日?\s*[-—–~～至到]\s*\d{1,2}\s*日?', ' ', t)
    t = re.sub(r'(20\d{2})?年?\s*\d{1,2}\s*月\s*\d{1,2}\s*日?', ' ', t)
    t = re.sub(r'\d{1,2}\s*月\s*底\s*前?', ' ', t)
    t = re.sub(r'\d{1,2}\s*月', ' ', t)
    t = re.sub(r'(20\d{2})\s*年', ' ', t)
    return t


def detect_types(text):
    out = []
    for word, atype in ACT_TYPES:
        if word in text and atype not in out:
            out.append(atype)
    return out


def _strip_noise(phrase):
    p = phrase
    for w in sorted(NOISE, key=len, reverse=True):
        p = p.replace(w, ' ')
    p = re.sub(r'[0-9]+', ' ', p)
    p = re.sub(r'\s+', ' ', p).strip(' 　、,，.。;；:：()（）【】[]“”"《》')
    return p


def extract_keywords(text, limit=8):
    """提取用于在大红本里检索的关键词。"""
    kws = []

    def add(w):
        w = (w or '').strip(' 　、,，.。;；:：()（）【】[]“”"《》')
        if len(w) < 2 or len(w) > 12:
            return
        if w in kws:
            return
        if re.fullmatch(r'[\d\W]+', w):
            return
        if w in EDGE_NOISE:
            return
        kws.append(w)

    # 1) 引号 / 书名号里的专有名词
    for m in re.finditer(r'[“"「『]([^”"」』]{2,12})[”"」』]', text):
        add(m.group(1))
    for m in re.finditer(r'《([^》]{2,12})》', text):
        add(m.group(1))

    # 2) 党建常见术语
    for term in sorted(KEY_TERMS, key=len, reverse=True):
        if term in text:
            add(term)

    # 3) 去掉时间、编号、引号内容后剩下的短语
    rest = strip_dates(text)
    rest = re.sub(r'[“"「『][^”"」』]*[”"」』]', ' ', rest)
    rest = re.sub(r'《[^》]*》', ' ', rest)
    rest = re.sub(r'[（(]\s*\d{1,2}\s*[）)]', ' ', rest)
    for phrase in re.split(r'[，,。；;、：:（）()【】\[\]\s]+', rest):
        p = _strip_noise(phrase)
        if not p:
            continue
        for piece in p.split(' '):
            if 2 <= len(piece) <= 12:
                add(piece)

    kws.sort(key=lambda w: -len(w))
    return kws[:limit]


def core_text(text):
    """用于模糊比对的核心文本：去掉时间、编号、引号，保留实词。"""
    t = strip_dates(text)
    t = re.sub(r'[（(]\s*\d{1,2}\s*[）)]', ' ', t)
    return t


def parse_requirements(text, default_year):
    """返回 (items, year)。items 为 dict 列表：
    quarter / seq / text / start_date / end_date / date_text / keywords / types
    """
    raw = (text or '').replace('\r\n', '\n').replace('\r', '\n')
    year = default_year
    m = re.search(r'(20\d{2})\s*年', raw[:80])
    if m:
        year = int(m.group(1))

    marks = [(mm.start(), mm.end(), CN_NUM[mm.group(1)]) for mm in QUARTER_RE.finditer(raw)]
    blocks = []
    if marks:
        head = _clean(raw[:marks[0][0]])
        head = re.sub(r'^20\d{2}\s*年[^：:]*[：:]', '', head).strip()
        if len(head) >= 6:
            blocks.append((None, head))
        for i, (s, e, q) in enumerate(marks):
            end = marks[i + 1][0] if i + 1 < len(marks) else len(raw)
            blocks.append((q, raw[e:end]))
    else:
        body = re.sub(r'^20\d{2}\s*年[^：:]*[：:]', '', raw)
        blocks.append((None, body))

    items = []
    for q, body in blocks:
        for seg in _split_items(body):
            t = _clean(seg)
            if len(t) < 4:
                continue
            s, e, dtxt = _extract_dates(t, year)
            quarter = q
            if quarter is None and s:
                quarter = (s.month - 1) // 3 + 1
            items.append(dict(
                quarter=quarter,
                text=t,
                start_date=s.isoformat() if s else '',
                end_date=e.isoformat() if e else '',
                date_text=dtxt,
                keywords=extract_keywords(t),
                types=detect_types(t),
            ))

    counters = {}
    for it in items:
        key = it['quarter']
        counters[key] = counters.get(key, 0) + 1
        it['seq'] = counters[key]
    return items, year


if __name__ == '__main__':
    import sys
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sample = sys.stdin.read()
    items, y = parse_requirements(sample, 2026)
    print('年度：', y, ' 条数：', len(items))
    for it in items:
        print('Q%s-%s  %s' % (it['quarter'], it['seq'], it['text']))
        print('    时间：%s ~ %s（%s）  类型：%s' % (it['start_date'], it['end_date'],
                                              it['date_text'], '、'.join(it['types'])))
        print('    关键词：%s' % '、'.join(it['keywords']))
