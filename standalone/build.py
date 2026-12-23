# -*- coding: utf-8 -*-
"""把模板 + style.css + 样例数据 合并成桌面单文件版：党支部手册核查工作台.html"""
import json, os, sqlite3, sys, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                      # party_review
CSS = os.path.join(ROOT, 'static', 'style.css')
DB = os.path.join(ROOT, 'data', 'party_review.db')
TPL = os.path.join(HERE, 'workbench.template.html')
DEFAULT_OUT = os.path.join(HERE, 'dist', '党支部手册核查工作台.html')
# 用法：py build.py [输出路径]    例：py build.py C:\Users\xxx\Desktop\党支部手册核查工作台.html
OUT = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUT


def sample_data():
    if not os.path.exists(DB):
        return None
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    br = cur.execute("SELECT * FROM branches WHERE code='SAMPLE'").fetchone()
    if not br:
        return None
    bid = br['id']
    acts = cur.execute("SELECT * FROM activities WHERE branch_id=?", (bid,)).fetchall()
    out_acts = []
    for a in acts:
        d = dict(a)
        out_acts.append({
            'type': d.get('type'), 'act_date': d.get('act_date'),
            'act_year': int(d['act_year']) if d.get('act_year') is not None else None,
            'act_month': int(d['act_month']) if d.get('act_month') is not None else None,
            'place': d.get('place') or '', 'host': d.get('host') or '', 'recorder': d.get('recorder') or '',
            'should_num': d.get('should_num'), 'actual_num': d.get('actual_num'),
            'topic': d.get('topic') or '', 'speaker': d.get('speaker') or '',
            'attendees': d.get('attendees') or '', 'leave_note': d.get('leave_note') or '',
            'body': (d.get('body') or '')[:2000],
        })
    f = cur.execute("SELECT * FROM manual_files WHERE branch_id=? ORDER BY id DESC LIMIT 1", (bid,)).fetchone()
    wps = []
    for w in cur.execute("SELECT * FROM work_points").fetchall():
        wps.append({'year': w['year'] if 'year' in w.keys() else 2026, 'title': w['title'], 'content': w['content'] or ''})
    tks = []
    for t in cur.execute("SELECT * FROM task_items").fetchall():
        tks.append({
            'year': t['year'], 'title': t['title'], 'requirement': t['requirement'] or '',
            'due_date': t['due_date'] or '', 'action_type': t['action_type'] or '',
            'keyword': t['keyword'] or '', 'suggestion': t['suggestion'] or '',
        })
    conn.close()
    return {
        'branch': {'name': br['name'], 'secretary_name': br['secretary_name'] or '', 'secretary_email': br['secretary_email'] or ''},
        'year': 2026,
        'file_name': f['file_name'] if f else '化工学院机关党支部_样例.docx',
        'member_count': f['member_count'] if f else 30,
        'activities': out_acts,
        'work_points': wps,
        'task_items': tks,
    }


def seed_branches():
    """把本机数据库里的支部名单注入单文件版作为默认支部（数据库里没有则返回空）。"""
    if not os.path.exists(DB):
        return []
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    out = []
    for i, r in enumerate(conn.execute('SELECT * FROM branches ORDER BY COALESCE(sort, 999), id').fetchall(), 1):
        k = r.keys()
        out.append({
            'id': i,
            'name': r['name'],
            'code': r['code'] or '',
            'secretary_name': r['secretary_name'] or '',
            'secretary_email': r['secretary_email'] or '',
            'org_member': (r['org_member'] if 'org_member' in k else '') or '',
            'propaganda_member': (r['propaganda_member'] if 'propaganda_member' in k else '') or '',
            'discipline_member': (r['discipline_member'] if 'discipline_member' in k else '') or '',
            'deputy_secretary': (r['deputy_secretary'] if 'deputy_secretary' in k else '') or '',
            'member_total': (r['member_total'] if 'member_total' in k else None),
            'has_group': 1 if r['has_group'] else 0,
            'sort': i,
        })
    conn.close()
    return out


def main():
    tpl = open(TPL, encoding='utf-8').read()
    css = open(CSS, encoding='utf-8').read()
    sd = sample_data()
    js = json.dumps(sd, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    html = tpl.replace('/*__STYLE_CSS__*/', css)
    html = html.replace('/*__SAMPLE_DATA__*/null', js)
    seeds = seed_branches()
    sjs = json.dumps(seeds, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    html = html.replace('/*__SEED_BRANCHES__*/null', sjs)
    out_dir = os.path.dirname(os.path.abspath(OUT))
    os.makedirs(out_dir, exist_ok=True)
    with open(OUT, 'w', encoding='utf-8', newline='\n') as fp:
        fp.write(html)
    print('written', OUT, len(html), 'chars; activities =', len(sd['activities']) if sd else 0,
          '; seed branches =', len(seeds))


if __name__ == '__main__':
    main()