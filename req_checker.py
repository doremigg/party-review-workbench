# -*- coding: utf-8 -*-
"""党委要求核查引擎。

对「要点与任务」里粘贴进来的每一条党委要求，在支部大红本里找对应或相似的内容，
并判断时间是否符合要求：

  已落实   找到对应记录，且时间落在要求范围内
  时间不符 找到对应内容，但时间不在要求范围内（提前 / 延后）
  未落实   要求时间已过，手册里找不到对应或相似内容
  未到期   要求时间还没结束，暂未找到记录
  待确认   只在无日期的手册章节里找到，或相似度不够，需组织员确认

结果写入 req_checks（保留人工改判）；未落实 / 时间不符会进告警中心并写进提醒邮件。
"""
import json
import re
from datetime import date

from db import get_conn, now_str
import req_parser

OK, LATE, MISS, PEND, SOON, NA = '已落实', '时间不符', '未落实', '待确认', '未到期', '不涉及'
STRONG, WEAK = 0.42, 0.25

SECTION_TITLES = {
    'basic_info': '党支部基本情况',
    'work_points': '党支部年度工作要点',
    'plan': '党支部“三会一课”年度计划',
    'members': '党员基本情况',
    'applicants': '入党申请人基本情况',
    'dues': '党员交纳党费情况',
    'training': '党员集中学习培训情况',
    'act_summary': '党支部活动情况',
    'open_affairs': '党支部党务公开情况',
    'year_summary': '党支部年度工作总结',
    'criticism': '批评与自我批评情况',
}

# 太常见、不能当作“内容相似”依据的双字组合
STOP_GRAMS = set()
for _w in ['工作', '学习', '召开', '开展', '进行', '完成', '落实', '传达', '提交', '组织',
           '安排', '支部', '党员', '党委', '学院', '会议', '记录', '时间', '参加', '人员',
           '情况', '内容', '相关', '有关', '全体', '通知', '要求', '精神', '讨论', '主题',
           '活动', '推荐', '提名', '酝酿', '名额', '分配', '预备', '人选', '候选', '同志',
           '领导', '讲话', '文件', '大会', '支委', '每月', '季度', '年度', '本次', '会上',
           '研究', '决定', '汇报', '通报', '审议', '表决', '同意', '通过', '提出', '强调',
           '指出', '认为', '表示', '发言', '交流', '结合', '根据', '按照', '为了', '做好']:
    STOP_GRAMS.add(_w)

STATUS_KEY = {OK: 'ok', LATE: 'late', MISS: 'miss', PEND: 'pend', SOON: 'soon', NA: 'na'}


# ---------------------------------------------------------------- 文本工具
def _norm(s):
    s = (s or '')
    s = s.replace('（', '(').replace('）', ')').replace('，', ',').replace('。', '.')
    s = re.sub(r'[\s　]+', '', s)
    s = re.sub(r'[^一-鿿A-Za-z0-9]', '', s)
    return s.lower()


def _bigrams(s):
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _gram_score(core_norm, doc_norm):
    grams = {g for g in _bigrams(core_norm) if g not in STOP_GRAMS}
    if not grams:
        return 0.0
    return sum(1 for g in grams if g in doc_norm) / len(grams)


def _pdate(s):
    try:
        return date.fromisoformat((s or '').strip())
    except (ValueError, AttributeError):
        return None


def _month_end(year, m):
    import calendar
    return date(year, m, calendar.monthrange(year, m)[1])


def _find_dates(text, year):
    out = []
    for m in re.finditer(r'(20\d{2})?年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', text):
        y = int(m.group(1)) if m.group(1) else year
        try:
            out.append((m.start(), date(y, int(m.group(2)), int(m.group(3)))))
        except ValueError:
            pass
    for m in re.finditer(r'(20\d{2})-(\d{1,2})-(\d{1,2})', text):
        try:
            out.append((m.start(), date(int(m.group(1)), int(m.group(2)), int(m.group(3)))))
        except ValueError:
            pass
    return out


def _snippet(text, pos, width=46):
    if pos is None:
        return (text or '')[:width]
    s = max(0, pos - 12)
    return (text or '')[s:s + width].replace('\n', ' ').strip()


# ---------------------------------------------------------------- 条目与语料
def load_items(conn, year, only_enabled=True):
    sql = "SELECT * FROM req_items WHERE year=?"
    if only_enabled:
        sql += " AND enabled=1"
    sql += " ORDER BY COALESCE(quarter,9), seq, id"
    out = []
    for r in conn.execute(sql, (year,)).fetchall():
        d = dict(r)
        text = d.get('text') or ''
        kws = [k.strip() for k in (d.get('keywords') or '').split(',') if k.strip()]
        d['kw_list'] = [(k, 2 if ('“%s”' % k) in text or ('"%s"' % k) in text
                         or ('《%s》' % k) in text else 1) for k in kws]
        d['core_norm'] = _norm(req_parser.core_text(text))
        d['types'] = req_parser.detect_types(text)
        d['win'] = _window(d, year)
        out.append(d)
    return out


def _window(item, year):
    s = _pdate(item.get('start_date'))
    e = _pdate(item.get('end_date'))
    q = item.get('quarter')
    if not s and not e:
        if q:
            m0 = (int(q) - 1) * 3 + 1
            s, e = date(year, m0, 1), _month_end(year, m0 + 2)
        else:
            s, e = date(year, 1, 1), date(year, 12, 31)
    elif s and not e:
        e = s
    elif e and not s:
        s = date(e.year, 1, 1)
    return s, e


def window_text(item):
    s, e = item['win']
    q = item.get('quarter')
    if item.get('start_date') and item.get('end_date') and s == e:
        return s.isoformat()
    if item.get('start_date') or item.get('end_date'):
        return '%s 至 %s' % (s.isoformat(), e.isoformat())
    if q:
        return '第%s季度内（%s 至 %s）' % ('一二三四'[int(q) - 1], s.isoformat(), e.isoformat())
    return '本年度内'


def _section_text(key, data):
    if key in ('work_points', 'year_summary'):
        return (data.get('text') or '')
    if key == 'basic_info':
        if isinstance(data, dict):
            return ' '.join(str(v) for v in data.values() if v)
        return ''
    if key == 'plan':
        parts = [data.get('note') or '']
        for r in data.get('rows') or []:
            if isinstance(r, dict):
                parts.append(' '.join(str(r.get(k) or '') for k in ('quarter', 'month', 'form', 'content')))
        return ' '.join(parts)
    if isinstance(data, dict) and ('rows' in data or 'headers' in data):
        parts = [' '.join(str(h) for h in (data.get('headers') or []))]
        for row in data.get('rows') or []:
            parts.append(' '.join(str(c) for c in row))
        return ' '.join(parts)
    return ''


def _docs(conn, branch_id, year):
    docs = []
    for a in conn.execute(
            "SELECT * FROM activities WHERE branch_id=? AND year=? "
            "ORDER BY COALESCE(act_month,99), act_date, id", (branch_id, year)).fetchall():
        text = ' '.join(str(a[k] or '') for k in
                        ('type', 'topic', 'body', 'speaker', 'attendees', 'place',
                         'host', 'recorder', 'leave_note'))
        raw = a['act_date'] or ''
        d, imprecise = None, False
        found = _find_dates(raw, year)
        if found:
            d = found[0][1]
        elif a['act_year'] and a['act_month']:
            d, imprecise = date(a['act_year'], a['act_month'], 1), True
        docs.append(dict(
            kind='活动记录', atype=a['type'],
            label='%s（%s）' % (a['type'], raw or '日期未填'),
            text=text, date=d, imprecise=imprecise, date_text=raw,
            dates=[], ref=dict(kind='activity', type=a['type'], date=raw,
                               topic=(a['topic'] or '')[:60])))
    for r in conn.execute(
            "SELECT key, data FROM manual_sections WHERE branch_id=? AND year=?",
            (branch_id, year)).fetchall():
        key = r['key']
        try:
            data = json.loads(r['data'] or 'null')
        except ValueError:
            continue
        if not data:
            continue
        text = _section_text(key, data)
        if not text.strip():
            continue
        docs.append(dict(
            kind='手册章节', atype=None,
            label=SECTION_TITLES.get(key, key),
            text=text, date=None, imprecise=False, date_text='',
            dates=_find_dates(text, year), ref=dict(kind='section', key=key)))
    return docs


# ---------------------------------------------------------------- 判定
def _score(item, doc):
    doc_norm = _norm(doc['text'])
    if not doc_norm:
        return 0.0, [], None, None
    hits, got, total, first_pos = [], 0, 0, None
    for kw, w in item['kw_list']:
        total += w
        kn = _norm(kw)
        if kn and kn in doc_norm:
            got += w
            hits.append(kw)
            pos = doc_norm.find(kn)
            if first_pos is None or pos < first_pos:
                first_pos = pos
    kw_score = (got / total) if total else 0.0
    bg = _gram_score(item['core_norm'], doc_norm)
    score = 0.45 * kw_score + 0.55 * bg
    if item['types'] and doc.get('atype') in item['types']:
        score = min(1.0, score + 0.10)
    if doc['kind'] == '手册章节' and not hits:
        score = 0.0

    d = doc.get('date')
    if doc['kind'] == '手册章节':
        d = None
        if hits and doc.get('dates'):
            pos = first_pos or 0
            near = min(doc['dates'], key=lambda p: abs(p[0] - pos))
            d = near[1]
    return score, hits, d, first_pos


def _in_window(d, imprecise, s, e):
    if d is None:
        return None
    if imprecise:
        lo = date(d.year, d.month, 1)
        hi = _month_end(d.year, d.month)
        if lo <= e and hi >= s:
            return 'ok'
        return 'early' if hi < s else 'late'
    if d < s:
        return 'early'
    if d > e:
        return 'late'
    return 'ok'


def evaluate(item, docs, today=None):
    """返回 (状态, 说明, 命中记录列表)。"""
    if today is None:
        today = date.today()
    s, e = item['win']
    win = window_text(item)
    cands = []
    for doc in docs:
        score, hits, d, pos = _score(item, doc)
        if score < WEAK:
            continue
        cands.append(dict(score=score, hits=hits, date=d, doc=doc,
                          pos=pos, inwin=_in_window(d, doc.get('imprecise'), s, e)))
    cands.sort(key=lambda c: (c['inwin'] == 'ok', c['score']), reverse=True)

    matched = [dict(label=c['doc']['label'], kind=c['doc']['kind'],
                    date=c['doc']['date_text'] or (c['date'].isoformat() if c['date'] else ''),
                    score=round(c['score'], 2), hits=c['hits'],
                    snippet=_snippet(c['doc']['text'], c['pos']))
               for c in cands[:3]]

    strong = [c for c in cands if c['score'] >= STRONG]
    if strong:
        ok = [c for c in strong if c['inwin'] == 'ok']
        if ok:
            c = ok[0]
            return OK, ('已落实：%s；命中关键词：%s；时间在要求范围（%s）内。'
                        % (c['doc']['label'], '、'.join(c['hits'][:4]) or '内容相似',
                           win)), matched
        dated = [c for c in strong if c['inwin'] in ('early', 'late')]
        if dated:
            c = dated[0]
            when = c['date'].isoformat() if c['date'] else c['doc']['date_text']
            word = '早于' if c['inwin'] == 'early' else '晚于'
            return LATE, ('找到对应内容（%s），但时间为 %s，%s要求时间（%s）。'
                          % (c['doc']['label'], when, word, win)), matched
        c = strong[0]
        return PEND, ('在手册「%s」中找到相关内容（命中：%s），但该处没有具体日期，'
                      '请人工确认时间是否符合要求（%s）。'
                      % (c['doc']['label'], '、'.join(c['hits'][:4]) or '内容相似', win)), matched

    if cands:
        c = cands[0]
        return PEND, ('找到疑似相关内容（相似度 %d%%）：%s；请人工确认是否算落实。'
                      % (round(c['score'] * 100), c['doc']['label'])), matched

    if e and e >= today:
        return SOON, ('要求时间尚未结束（%s），暂未在手册中找到对应记录。' % win), matched
    return MISS, ('手册中未找到对应或相似内容（要求时间：%s）。' % win), matched


# ---------------------------------------------------------------- 存储与告警
def _upsert(conn, branch_id, year, req_id, status, detail, matched, ts):
    conn.execute(
        "INSERT INTO req_checks(branch_id, year, req_id, auto_status, auto_detail, matched, "
        "updated_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(branch_id, year, req_id) DO UPDATE SET "
        "auto_status=excluded.auto_status, auto_detail=excluded.auto_detail, "
        "matched=excluded.matched, updated_at=excluded.updated_at",
        (branch_id, year, req_id, status, detail,
         json.dumps(matched, ensure_ascii=False), ts))


def sync_alerts(conn, branch_id, year):
    """按最终结论重建该支部的党委要求告警（只动 req_ 前缀）。"""
    conn.execute("DELETE FROM alerts WHERE branch_id=? AND year=? AND rule_key LIKE 'req_%'",
                 (branch_id, year))
    rows = conn.execute(
        "SELECT c.auto_status, c.auto_detail, c.manual_status, c.note, "
        "r.id, r.text, r.quarter, r.start_date, r.end_date "
        "FROM req_checks c JOIN req_items r ON r.id=c.req_id "
        "WHERE c.branch_id=? AND c.year=?", (branch_id, year)).fetchall()
    for r in rows:
        st = r['manual_status'] or r['auto_status'] or PEND
        if st not in (MISS, LATE):
            continue
        item = dict(r)
        item['win'] = _window(item, year)
        label = '未落实' if st == MISS else '时间不符'
        short = re.sub(r'\s+', ' ', r['text'] or '')[:34]
        msg = '【党委要求·%s】%s：%s' % (label, short, (r['auto_detail'] or '')[:70])
        if r['note']:
            msg += '（改判备注：%s）' % r['note'][:30]
        conn.execute(
            "INSERT INTO alerts(branch_id, year, rule_key, period_label, message, level, "
            "resolved, created_at) VALUES(?,?,?,?,?,?,0,?)",
            (branch_id, year, 'req_%d' % r['id'], window_text(item), msg,
             'red' if st == MISS else 'amber', now_str()))


def compute_branch(branch_id, year, conn=None):
    """对单个支部跑一遍党委要求核查，返回统计。"""
    own = conn is None
    if own:
        conn = get_conn()
    try:
        items = load_items(conn, year)
        docs = _docs(conn, branch_id, year)
        ts = now_str()
        today = date.today()
        for it in items:
            status, detail, matched = evaluate(it, docs, today)
            _upsert(conn, branch_id, year, it['id'], status, detail, matched, ts)
        keep = [it['id'] for it in items]
        if keep:
            q = "DELETE FROM req_checks WHERE branch_id=? AND year=? AND req_id NOT IN (%s)" % (
                ','.join('?' * len(keep)))
            conn.execute(q, [branch_id, year] + keep)
        else:
            conn.execute("DELETE FROM req_checks WHERE branch_id=? AND year=?",
                         (branch_id, year))
        sync_alerts(conn, branch_id, year)
        conn.commit()
        return branch_summary(conn, branch_id, year)
    finally:
        if own:
            conn.close()


def compute_all(year, only_with_manual=True):
    conn = get_conn()
    if only_with_manual:
        ids = [r['branch_id'] for r in conn.execute(
            "SELECT DISTINCT branch_id FROM manual_files WHERE year=?", (year,)).fetchall()]
    else:
        ids = [r['id'] for r in conn.execute("SELECT id FROM branches").fetchall()]
    conn.close()
    for bid in ids:
        compute_branch(bid, year)
    return ids


def judge(branch_id, year, req_id, status, note, reviewer):
    """组织员人工改判：记录改判人与时间；status 为空表示清除人工改判。"""
    conn = get_conn()
    ts = now_str()
    row = conn.execute(
        "SELECT id FROM req_checks WHERE branch_id=? AND year=? AND req_id=?",
        (branch_id, year, req_id)).fetchone()
    if row:
        conn.execute(
            "UPDATE req_checks SET manual_status=?, note=?, reviewer=?, updated_at=? WHERE id=?",
            (status or None, note or None, reviewer if status else None, ts, row['id']))
    else:
        conn.execute(
            "INSERT INTO req_checks(branch_id, year, req_id, auto_status, auto_detail, matched, "
            "manual_status, note, reviewer, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (branch_id, year, req_id, PEND, '', '[]', status or None, note or None,
             reviewer if status else None, ts))
    sync_alerts(conn, branch_id, year)
    conn.commit()
    conn.close()


def branch_summary(conn, branch_id, year):
    rows = conn.execute(
        "SELECT auto_status, manual_status FROM req_checks WHERE branch_id=? AND year=?",
        (branch_id, year)).fetchall()
    out = {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0, 'na': 0, 'total': len(rows)}
    for r in rows:
        st = r['manual_status'] or r['auto_status'] or PEND
        out[STATUS_KEY.get(st, 'pend')] += 1
    return out


def summary_by_branch(year):
    conn = get_conn()
    rows = conn.execute(
        "SELECT branch_id, auto_status, manual_status FROM req_checks WHERE year=?",
        (year,)).fetchall()
    conn.close()
    out = {}
    for r in rows:
        d = out.setdefault(r['branch_id'],
                           {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0, 'na': 0,
                            'total': 0})
        d['total'] += 1
        st = r['manual_status'] or r['auto_status'] or PEND
        d[STATUS_KEY.get(st, 'pend')] += 1
    return out


def items_overview(year):
    """每条要求在各支部的落实情况：{req_id: {...}}。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT req_id, auto_status, manual_status FROM req_checks WHERE year=?",
        (year,)).fetchall()
    conn.close()
    out = {}
    for r in rows:
        d = out.setdefault(r['req_id'],
                           {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0, 'na': 0,
                            'total': 0})
        d['total'] += 1
        st = r['manual_status'] or r['auto_status'] or PEND
        d[STATUS_KEY.get(st, 'pend')] += 1
    return out


def failing_items(branch_id, year):
    """未落实 / 时间不符的条目（含要求原文与时间），用于提醒邮件。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT c.auto_detail, c.note, c.manual_status, c.auto_status, "
        "r.text, r.quarter, r.start_date, r.end_date, r.keywords "
        "FROM req_checks c JOIN req_items r ON r.id=c.req_id "
        "WHERE c.branch_id=? AND c.year=? AND "
        "COALESCE(c.manual_status, c.auto_status) IN (?,?) ORDER BY r.quarter, r.seq",
        (branch_id, year, MISS, LATE)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d['status'] = d['manual_status'] or d['auto_status']
        d['win'] = _window(d, year)
        out.append(d)
    return out


def pending_count(branch_id, year):
    conn = get_conn()
    n = conn.execute(
        "SELECT COUNT(*) c FROM req_checks WHERE branch_id=? AND year=? "
        "AND COALESCE(manual_status, auto_status)=?", (branch_id, year, PEND)).fetchone()['c']
    conn.close()
    return n


if __name__ == '__main__':
    import sys
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    y = int(sys.argv[1]) if len(sys.argv) > 1 else date.today().year
    ids = compute_all(y)
    print('党委要求核查完成，支部数：', len(ids))
