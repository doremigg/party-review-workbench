# -*- coding: utf-8 -*-
"""党委组织员核查工作台 —— Flask 应用（界面重做版）。"""
import os
import csv
import io
import json
import datetime
from urllib.parse import urlencode, quote

from flask import (Flask, render_template, request, redirect, url_for,
                   flash, Response)

from db import init_db, get_conn, UPLOAD_DIR, now_str, get_setting, set_setting
import parser as docx_parser
import checker
import content_checker
import req_checker
import req_parser
import emailer
import viewmodel as vm

app = Flask(__name__)
app.secret_key = 'party-review-local'
app.config['MAX_CONTENT_LENGTH'] = 80 * 1024 * 1024

DEFAULT_YEAR = datetime.date.today().year

init_db()


# ---------- 通用工具 ----------
def current_year():
    y = request.args.get('year', type=int)
    return y or DEFAULT_YEAR


def year_url(delta):
    args = dict(request.args)
    args['year'] = current_year() + delta
    return request.path + '?' + urlencode(args)


@app.context_processor
def inject_globals():
    year = current_year()
    conn = get_conn()
    alerts = conn.execute(
        "SELECT COUNT(*) c FROM alerts WHERE year=? AND resolved=0", (year,)).fetchone()['c']
    conn.close()
    return dict(year=year, nav_alerts=alerts, smtp_ready=emailer.smtp_ready(),
                reviewer=get_setting('reviewer_name', '组织员') or '组织员',
                today=datetime.date.today().isoformat(), year_url=year_url)


app.jinja_env.globals['status_class'] = vm.status_class


def _redirect_back(default_endpoint='overview', **kw):
    ref = request.form.get('next') or request.args.get('next')
    if ref and ref.startswith('/'):
        return redirect(ref)
    return redirect(url_for(default_endpoint, **kw))


def _save_sections(conn, branch_id, year, sections):
    """把解析出的手册正文章节整份替换写入。"""
    conn.execute("DELETE FROM manual_sections WHERE branch_id=? AND year=?", (branch_id, year))
    for key, data in (sections or {}).items():
        conn.execute(
            "INSERT INTO manual_sections(branch_id, year, key, data, updated_at) "
            "VALUES(?,?,?,?,?)",
            (branch_id, year, key, json.dumps(data, ensure_ascii=False), now_str()))


def _recompute_branch(branch_id, year):
    """规定动作 + 内容核查 + 党委要求，三层一起重算（顺序不能乱：数量核查会清空告警）。"""
    s = checker.compute_branch(branch_id, year)
    c = content_checker.compute_branch(branch_id, year)
    r = req_checker.compute_branch(branch_id, year)
    return s, c, r


def _recompute_all(year):
    checker.compute_all(year)
    ids = content_checker.compute_all(year)
    req_checker.compute_all(year)
    return ids


# ---------- 概览 ----------
@app.route('/')
def overview():
    year = current_year()
    conn = get_conn()
    rules = conn.execute(
        "SELECT * FROM check_rules WHERE enabled=1 ORDER BY sort").fetchall()
    conn.close()
    cc = content_checker.summary_by_branch(year)
    cc_total = {'ok': 0, 'bad': 0, 'pend': 0, 'na': 0, 'total': 0, 'branches': 0}
    for d in cc.values():
        cc_total['branches'] += 1
        for k in ('ok', 'bad', 'pend', 'na', 'total'):
            cc_total[k] += d.get(k, 0)
    rq = req_checker.summary_by_branch(year)
    rq_total = {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0, 'na': 0, 'total': 0,
                'branches': 0}
    for d in rq.values():
        rq_total['branches'] += 1
        for k in ('ok', 'late', 'miss', 'pend', 'soon', 'na', 'total'):
            rq_total[k] += d.get(k, 0)
    return render_template(
        'overview.html',
        kpi=vm.kpis(year),
        rows=vm.branches_overview(year),
        heat=vm.month_heatmap(year),
        todo=vm.month_todo(year),
        rules=rules,
        cc=cc, cc_total=cc_total,
        rq=rq, rq_total=rq_total, rq_items=vm.req_admin_items(year),
    )


@app.route('/recompute')
def recompute():
    year = current_year()
    res = checker.compute_all(year)
    ids = content_checker.compute_all(year)
    req_checker.compute_all(year)
    flash(f'已重新核查 {len(res)} 个已提交手册的支部（{year} 年度），'
          f'其中 {len(ids)} 个支部完成内容核查与党委要求核查', 'success')
    return redirect(url_for('overview', year=year))


# ---------- 支部 ----------
@app.route('/branches')
def branches():
    year = current_year()
    return render_template('branches.html', rows=vm.branches_overview(year),
                           cc=content_checker.summary_by_branch(year),
                           rq=req_checker.summary_by_branch(year))


def _branch_form_values(form):
    """从表单读取支部信息（含支委班子、总人数）。"""
    total = form.get('member_total', '').strip()
    try:
        total = int(total)
    except ValueError:
        total = None
    return (
        form.get('name', '').strip(),
        form.get('code', '').strip(),
        form.get('secretary_name', '').strip(),
        form.get('secretary_email', '').strip(),
        form.get('org_member', '').strip(),
        form.get('propaganda_member', '').strip(),
        form.get('discipline_member', '').strip(),
        form.get('deputy_secretary', '').strip(),
        total,
        1 if form.get('has_group') else 0,
    )


@app.route('/branches/new', methods=['POST'])
def branch_new():
    year = current_year()
    conn = get_conn()
    mx = conn.execute("SELECT COALESCE(MAX(sort),0) m FROM branches").fetchone()['m']
    conn.execute(
        "INSERT INTO branches(name, code, secretary_name, secretary_email, org_member, "
        "propaganda_member, discipline_member, deputy_secretary, member_total, has_group, sort) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        _branch_form_values(request.form) + (mx + 1,))
    conn.commit()
    conn.close()
    flash('已新增支部', 'success')
    return redirect(url_for('branches', year=year))


@app.route('/branches/<int:branch_id>/edit', methods=['GET', 'POST'])
def branch_edit(branch_id):
    year = current_year()
    conn = get_conn()
    if request.method == 'POST':
        conn.execute(
            "UPDATE branches SET name=?, code=?, secretary_name=?, secretary_email=?, "
            "org_member=?, propaganda_member=?, discipline_member=?, deputy_secretary=?, "
            "member_total=?, has_group=? WHERE id=?",
            _branch_form_values(request.form) + (branch_id,))
        conn.commit()
        conn.close()
        _recompute_branch(branch_id, year)
        flash('支部信息已保存', 'success')
        return redirect(url_for('branch_detail', branch_id=branch_id, year=year))
    branch = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    conn.close()
    if branch is None:
        flash('支部不存在', 'error')
        return redirect(url_for('branches', year=year))
    return render_template('branch_edit.html', branch=branch, is_new=False)


@app.route('/branches/<int:branch_id>/delete', methods=['POST'])
def branch_delete(branch_id):
    year = current_year()
    conn = get_conn()
    for t in ('activities', 'self_checks', 'alerts', 'manual_files', 'emails',
              'manual_sections', 'content_checks', 'req_checks'):
        conn.execute(f"DELETE FROM {t} WHERE branch_id=?", (branch_id,))
    conn.execute("DELETE FROM branches WHERE id=?", (branch_id,))
    conn.commit()
    conn.close()
    flash('支部已删除', 'success')
    return redirect(url_for('branches', year=year))


@app.route('/branch/<int:branch_id>')
def branch_detail(branch_id):
    year = current_year()
    tab = request.args.get('tab', 'checks')
    sub = request.args.get('sub', '')
    conn = get_conn()
    branch = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    if branch is None:
        conn.close()
        flash('支部不存在', 'error')
        return redirect(url_for('branches', year=year))
    files = conn.execute(
        "SELECT * FROM manual_files WHERE branch_id=? AND year=? ORDER BY id DESC",
        (branch_id, year)).fetchall()
    emails = conn.execute(
        "SELECT * FROM emails WHERE branch_id=? AND year=? ORDER BY id DESC LIMIT 30",
        (branch_id, year)).fetchall()
    stats = conn.execute(
        "SELECT COUNT(*) total, "
        "COALESCE(SUM(CASE WHEN status='达标' THEN 1 ELSE 0 END),0) passed, "
        "COALESCE(SUM(CASE WHEN status='逾期' THEN 1 ELSE 0 END),0) overdue, "
        "COALESCE(SUM(CASE WHEN status='进行中' THEN 1 ELSE 0 END),0) ongoing "
        "FROM self_checks WHERE branch_id=? AND year=?", (branch_id, year)).fetchone()
    act_count = conn.execute(
        "SELECT COUNT(*) c FROM activities WHERE branch_id=? AND year=?",
        (branch_id, year)).fetchone()['c']
    members = conn.execute(
        "SELECT MAX(member_count) m FROM manual_files WHERE branch_id=? AND year=?",
        (branch_id, year)).fetchone()['m']
    alerts = conn.execute(
        "SELECT COUNT(*) c FROM alerts WHERE branch_id=? AND year=? AND resolved=0",
        (branch_id, year)).fetchone()['c']
    conn.close()

    total = stats['total'] or 0
    manual = vm.manual_view(branch_id, year)
    cc = vm.content_view(branch_id, year)
    rq = vm.req_view(branch_id, year)
    return render_template(
        'branch.html', branch=branch, tab=tab, sub=sub, files=files, emails=emails,
        grid=vm.build_grid(branch_id, year), tasks=vm.task_rows(branch_id, year),
        overdue=vm.overdue_list(branch_id, year),
        groups=vm.activities_grouped(branch_id, year),
        manual=manual, cc=cc, rq=rq,
        stats=dict(total=total, passed=stats['passed'], overdue=stats['overdue'],
                   ongoing=stats['ongoing'],
                   rate=round(stats['passed'] / total * 100) if total else None,
                   acts=act_count, alerts=alerts, members=members))


@app.route('/branch/<int:branch_id>/recompute')
def branch_recompute(branch_id):
    year = current_year()
    s, c, r = _recompute_branch(branch_id, year)
    flash(f'已重新核查：数量达标 {s["passed"]}/{s["total"]}、逾期 {s["overdue"]}；'
          f'内容核查 符合 {c["ok"]}、不符合 {c["bad"]}、待确认 {c["pend"]}；'
          f'党委要求 已落实 {r["ok"]}、时间不符 {r["late"]}、未落实 {r["miss"]}', 'success')
    return redirect(url_for('branch_detail', branch_id=branch_id, year=year))


@app.route('/req/judge', methods=['POST'])
def req_judge():
    """组织员对党委要求条目人工改判（记录改判人与时间）。"""
    year = request.form.get('year', type=int) or DEFAULT_YEAR
    branch_id = request.form.get('branch_id', type=int)
    req_id = request.form.get('req_id', type=int)
    status = (request.form.get('status') or '').strip()
    note = (request.form.get('note') or '').strip()
    if branch_id is None or req_id is None:
        flash('参数不完整', 'error')
        return _redirect_back('branch_detail', branch_id=branch_id or 1, year=year)
    if status and status not in ('已落实', '时间不符', '未落实', '不涉及'):
        flash('改判结论只能是 已落实 / 时间不符 / 未落实 / 不涉及', 'error')
        return _redirect_back('branch_detail', branch_id=branch_id, year=year)
    reviewer = get_setting('reviewer_name', '组织员') or '组织员'
    req_checker.judge(branch_id, year, req_id, status, note, reviewer)
    flash('已记录改判：%s（改判人 %s）' % (status or '清除人工改判', reviewer), 'success')
    return _redirect_back('branch_detail', branch_id=branch_id, year=year)


@app.route('/content/judge', methods=['POST'])
def content_judge():
    """组织员人工改判（记录改判人与时间）。"""
    year = request.form.get('year', type=int) or DEFAULT_YEAR
    branch_id = request.form.get('branch_id', type=int)
    rule_id = request.form.get('rule_id', type=int)
    status = (request.form.get('status') or '').strip()
    note = (request.form.get('note') or '').strip()
    if branch_id is None or rule_id is None:
        flash('参数不完整', 'error')
        return _redirect_back('branch_detail', branch_id=branch_id or 1, year=year)
    if status and status not in ('符合', '不符合', '不涉及'):
        flash('改判结论只能是“是 / 否 / 不涉及”', 'error')
        return _redirect_back('branch_detail', branch_id=branch_id, year=year)
    reviewer = get_setting('reviewer_name', '组织员') or '组织员'
    content_checker.judge(branch_id, year, rule_id, status, note, reviewer)
    flash('已记录改判：%s（改判人 %s）' % (status or '清除人工改判', reviewer), 'success')
    return _redirect_back('branch_detail', branch_id=branch_id, year=year)


@app.route('/branch/<int:branch_id>/export.csv')
def branch_export(branch_id):
    year = current_year()
    conn = get_conn()
    branch = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    rows = conn.execute(
        "SELECT * FROM self_checks WHERE branch_id=? AND year=? ORDER BY id",
        (branch_id, year)).fetchall()
    names = {r['key']: r['name'] for r in conn.execute("SELECT * FROM check_rules").fetchall()}
    for t in conn.execute("SELECT * FROM task_items").fetchall():
        names[f"task_{t['id']}"] = t['title']
    conn.close()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['支部', '年度', '检查项', '周期', '状态', '完成次数', '说明'])
    for r in rows:
        w.writerow([branch['name'], year, names.get(r['rule_key'], r['rule_key']),
                    r['period_label'], r['status'], r['count'], r['evidence']])
    data = '\ufeff' + buf.getvalue()
    fn = f"{branch['name']}_{year}_自查表.csv"
    return Response(data, mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fn)}"})


@app.route('/export/overview.csv')
def overview_export():
    year = current_year()
    rows = vm.branches_overview(year)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['支部', '书记', '邮箱', '组织委员', '宣传委员', '纪检委员', '副书记', '总人数',
                '提交文件数', '最近提交', '核查项', '达标', '逾期',
                '进行中', '达标率%', '未处理告警'])
    for r in rows:
        b = r['branch']
        w.writerow([b['name'], b['secretary_name'] or '', b['secretary_email'] or '',
                    b['org_member'] or '', b['propaganda_member'] or '',
                    b['discipline_member'] or '', b['deputy_secretary'] or '',
                    b['member_total'] if b['member_total'] is not None else '',
                    r['files'], r['last_at'] or '', r['total'], r['passed'], r['overdue'],
                    r['ongoing'], r['rate'] if r['rate'] is not None else '',
                    r['alerts']])
    data = '\ufeff' + buf.getvalue()
    fn = f'{year}年度支部核查总览.csv'
    return Response(data, mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(fn)}"})


# ---------- 党委要求（粘贴文本 → 核查要求） ----------
def _clear_req(conn, year):
    conn.execute("DELETE FROM req_items WHERE year=?", (year,))
    conn.execute("DELETE FROM req_checks WHERE year=?", (year,))
    conn.execute("DELETE FROM alerts WHERE year=? AND rule_key LIKE 'req_%'", (year,))


@app.route('/points')
def points():
    year = current_year()
    items = vm.req_admin_items(year)
    conn = get_conn()
    legacy_tasks = conn.execute(
        "SELECT COUNT(*) c FROM task_items WHERE year=?", (year,)).fetchone()['c']
    legacy_wps = conn.execute(
        "SELECT COUNT(*) c FROM work_points WHERE year=?", (year,)).fetchone()['c']
    n_branch = conn.execute(
        "SELECT COUNT(DISTINCT branch_id) c FROM manual_files WHERE year=?",
        (year,)).fetchone()['c']
    conn.close()
    total = {'ok': 0, 'late': 0, 'miss': 0, 'pend': 0, 'soon': 0, 'na': 0, 'total': 0}
    for it in items:
        for k in total:
            total[k] += it['ov'].get(k, 0)
    return render_template('points.html', req_items=items, groups=vm.req_groups(items),
                           total=total, legacy_tasks=legacy_tasks, legacy_wps=legacy_wps,
                           n_branch=n_branch)


@app.route('/points/parse', methods=['POST'])
def points_parse():
    """把粘贴的党委要求文本自动识别成核查要求条目并入库。"""
    year = current_year()
    text = (request.form.get('text') or '').strip()
    mode = (request.form.get('mode') or 'append').strip()
    if not text:
        flash('请先在文本框里粘贴党委要求', 'error')
        return redirect(url_for('points', year=year))
    items, parsed_year = req_parser.parse_requirements(text, year)
    if not items:
        flash('没有识别出条目。请按“【一季度】（1）2月4日……”这类写法粘贴。', 'error')
        return redirect(url_for('points', year=year))

    conn = get_conn()
    if mode == 'replace':
        _clear_req(conn, parsed_year)
    base = {}
    if mode != 'replace':
        for r in conn.execute(
                "SELECT quarter, MAX(seq) m FROM req_items WHERE year=? GROUP BY quarter",
                (parsed_year,)).fetchall():
            base[r['quarter']] = r['m'] or 0
    for it in items:
        q = it['quarter']
        base[q] = base.get(q, 0) + 1
        conn.execute(
            "INSERT INTO req_items(year, quarter, seq, text, start_date, end_date, keywords, "
            "source, enabled, created_at) VALUES(?,?,?,?,?,?,?,?,1,?)",
            (parsed_year, q, base[q], it['text'], it['start_date'], it['end_date'],
             ','.join(it['keywords']), text[:200], now_str()))
    conn.commit()
    conn.close()
    ids = _recompute_all(parsed_year)
    qn = {}
    for it in items:
        qn[it['quarter']] = qn.get(it['quarter'], 0) + 1
    parts = '、'.join('第%s季度 %d 条' % ('一二三四'[q - 1], n) for q, n in sorted(
        qn.items(), key=lambda kv: (kv[0] is None, kv[0] or 0)))
    flash('已识别 %d 条核查要求（%s），年度 %d；已对 %d 个挂接手册的支部完成核查。'
          % (len(items), parts, parsed_year, len(ids)), 'success')
    return redirect(url_for('points', year=parsed_year))


@app.route('/points/req/edit/<int:rid>', methods=['POST'])
def req_edit(rid):
    year = current_year()
    text = (request.form.get('text') or '').strip()
    quarter = request.form.get('quarter', type=int)
    start = (request.form.get('start_date') or '').strip()
    end = (request.form.get('end_date') or '').strip()
    kws = (request.form.get('keywords') or '').strip()
    conn = get_conn()
    row = conn.execute("SELECT * FROM req_items WHERE id=?", (rid,)).fetchone()
    if row is None:
        conn.close()
        flash('条目不存在', 'error')
        return redirect(url_for('points', year=year))
    y = row['year']
    if not text:
        conn.close()
        flash('要求原文不能为空', 'error')
        return redirect(url_for('points', year=y))
    if not start and not end:
        s, e, _ = req_parser._extract_dates(text, y)
        start = s.isoformat() if s else ''
        end = e.isoformat() if e else ''
    if not kws:
        kws = ','.join(req_parser.extract_keywords(text))
    conn.execute(
        "UPDATE req_items SET text=?, quarter=?, start_date=?, end_date=?, keywords=? WHERE id=?",
        (text, quarter, start, end, kws, rid))
    conn.commit()
    conn.close()
    _recompute_all(y)
    flash('已保存修改并重新核查', 'success')
    return redirect(url_for('points', year=y))


@app.route('/points/req/delete/<int:rid>', methods=['POST'])
def req_delete(rid):
    year = current_year()
    conn = get_conn()
    row = conn.execute("SELECT year FROM req_items WHERE id=?", (rid,)).fetchone()
    if row:
        y = row['year']
        conn.execute("DELETE FROM req_items WHERE id=?", (rid,))
        conn.execute("DELETE FROM req_checks WHERE req_id=?", (rid,))
        conn.execute("DELETE FROM alerts WHERE year=? AND rule_key=?", (y, 'req_%d' % rid))
        conn.commit()
        conn.close()
        _recompute_all(y)
        flash('已删除该条核查要求', 'success')
        return redirect(url_for('points', year=y))
    conn.close()
    flash('条目不存在', 'error')
    return redirect(url_for('points', year=year))


@app.route('/points/req/clear', methods=['POST'])
def req_clear():
    year = current_year()
    conn = get_conn()
    _clear_req(conn, year)
    conn.commit()
    conn.close()
    _recompute_all(year)
    flash('已清空 %d 年度的全部核查要求', 'success')
    return redirect(url_for('points', year=year))


@app.route('/points/legacy/convert', methods=['POST'])
def points_legacy_convert():
    """把旧版「任务清单」转成核查要求，并移除旧任务。"""
    year = current_year()
    conn = get_conn()
    tasks = conn.execute(
        "SELECT * FROM task_items WHERE year=? ORDER BY COALESCE(due_date,'9999'), id",
        (year,)).fetchall()
    n = 0
    base = {}
    for r in conn.execute(
            "SELECT quarter, MAX(seq) m FROM req_items WHERE year=? GROUP BY quarter",
            (year,)).fetchall():
        base[r['quarter']] = r['m'] or 0
    for t in tasks:
        text = (t['title'] or '').strip()
        if t['requirement']:
            text += '（%s）' % t['requirement'].strip()
        if not text:
            continue
        s, e, _ = req_parser._extract_dates(text, year)
        start = (t['due_date'] or (s.isoformat() if s else '')).strip()
        end = (t['due_date'] or (e.isoformat() if e else '')).strip()
        q = None
        if start:
            try:
                q = (int(start[5:7]) - 1) // 3 + 1
            except ValueError:
                q = None
        kws = (t['keyword'] or '').strip() or ','.join(req_parser.extract_keywords(text))
        base[q] = base.get(q, 0) + 1
        conn.execute(
            "INSERT INTO req_items(year, quarter, seq, text, start_date, end_date, keywords, "
            "source, enabled, created_at) VALUES(?,?,?,?,?,?,?,?,1,?)",
            (year, q, base[q], text, start, end, kws, '旧版任务清单', now_str()))
        n += 1
    conn.execute("DELETE FROM task_items WHERE year=?", (year,))
    conn.commit()
    conn.close()
    _recompute_all(year)
    flash('已把旧版任务清单 %d 条转为核查要求，并移除旧任务' % n, 'success')
    return redirect(url_for('points', year=year))


# ---------- 手册挂接 ----------
@app.route('/attach')
def attach():
    year = current_year()
    conn = get_conn()
    branches = conn.execute(
        "SELECT * FROM branches ORDER BY COALESCE(sort,999), id").fetchall()
    files = conn.execute(
        "SELECT f.*, b.name branch_name FROM manual_files f JOIN branches b ON b.id=f.branch_id "
        "WHERE f.year=? ORDER BY f.id DESC", (year,)).fetchall()
    conn.close()
    return render_template('attach.html', branches=branches, files=files,
                           preselect=request.args.get('branch_id', type=int))


@app.route('/attach/upload', methods=['POST'])
def attach_upload():
    year = request.form.get('year', type=int) or DEFAULT_YEAR
    branch_id = request.form.get('branch_id', type=int)
    path = (request.form.get('file_path') or '').strip()
    file = request.files.get('file')

    if branch_id is None:
        flash('请先选择支部', 'error')
        return redirect(url_for('attach', year=year))

    if file and file.filename:
        fname = os.path.basename(file.filename)
        safe = f"{branch_id}_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}_{fname}"
        save_to = os.path.join(UPLOAD_DIR, safe)
        file.save(save_to)
        src = save_to
    elif path and os.path.exists(path):
        src = path
        fname = os.path.basename(path)
    else:
        flash('请上传 .docx 文件，或填写有效的本机文件路径', 'error')
        return redirect(url_for('attach', year=year))

    if not fname.lower().endswith('.docx'):
        flash('目前只支持 Word(.docx) 格式的大红本', 'error')
        return redirect(url_for('attach', year=year))

    conn = get_conn()
    try:
        res = docx_parser.parse_docx(src, year_default=year)
        conn.execute("DELETE FROM activities WHERE branch_id=? AND year=?", (branch_id, year))
        for a in res['activities']:
            conn.execute(
                "INSERT INTO activities(branch_id, year, file_id, type, act_date, act_year, act_month, "
                "place, host, recorder, should_num, actual_num, topic, speaker, attendees, leave_note, body) "
                "VALUES(:branch_id,:year,:file_id,:type,:act_date,:act_year,:act_month,:place,:host,:recorder,"
                ":should_num,:actual_num,:topic,:speaker,:attendees,:leave_note,:body)",
                dict(a, branch_id=branch_id, year=year, file_id=None))
        _save_sections(conn, branch_id, year, res.get('sections'))
        n_acts = len(res['activities'])
        n_mem = len(res['members'])
        n_sec = len(res.get('sections') or {})
        conn.execute(
            "INSERT INTO manual_files(branch_id, year, file_path, file_name, uploaded_at, "
            "parse_status, parse_detail, member_count) VALUES(?,?,?,?,?,?,?,?)",
            (branch_id, year, src, fname, now_str(), 'ok',
             f'解析成功：活动 {n_acts} 条、党员 {n_mem} 名、手册章节 {n_sec} 项', n_mem))
        conn.commit()
        conn.close()
        s, c, r = _recompute_branch(branch_id, year)
        flash(f'《{fname}》挂接成功：解析出活动 {n_acts} 条、党员 {n_mem} 名、手册章节 {n_sec} 项；'
              f'数量核查 {s["total"]} 项，达标 {s["passed"]}，逾期 {s["overdue"]}；'
              f'内容核查 符合 {c["ok"]}、不符合 {c["bad"]}、待确认 {c["pend"]}；'
              f'党委要求 已落实 {r["ok"]}、时间不符 {r["late"]}、未落实 {r["miss"]}', 'success')
    except Exception as e:
        conn.execute(
            "INSERT INTO manual_files(branch_id, year, file_path, file_name, uploaded_at, "
            "parse_status, parse_detail) VALUES(?,?,?,?,?,?,?)",
            (branch_id, year, src, fname, now_str(), 'error', str(e)))
        conn.commit()
        conn.close()
        flash(f'解析失败：{e}', 'error')

    return _redirect_back('branch_detail', branch_id=branch_id, year=year)


@app.route('/attach/delete/<int:fid>', methods=['POST'])
def attach_delete(fid):
    year = current_year()
    conn = get_conn()
    f = conn.execute("SELECT * FROM manual_files WHERE id=?", (fid,)).fetchone()
    if f:
        conn.execute("DELETE FROM manual_files WHERE id=?", (fid,))
        left = conn.execute(
            "SELECT COUNT(*) c FROM manual_files WHERE branch_id=? AND year=?",
            (f['branch_id'], f['year'])).fetchone()['c']
        conn.commit()
        conn.close()
        if left == 0:
            conn2 = get_conn()
            checker.clear_branch(conn2, f['branch_id'], f['year'])
            conn2.execute("DELETE FROM manual_sections WHERE branch_id=? AND year=?",
                          (f['branch_id'], f['year']))
            conn2.execute("DELETE FROM content_checks WHERE branch_id=? AND year=?",
                          (f['branch_id'], f['year']))
            conn2.execute("DELETE FROM req_checks WHERE branch_id=? AND year=?",
                          (f['branch_id'], f['year']))
            conn2.execute("DELETE FROM alerts WHERE branch_id=? AND year=? AND "
                          "(rule_key LIKE 'content_%' OR rule_key LIKE 'req_%')",
                          (f['branch_id'], f['year']))
            conn2.commit()
            conn2.close()
        else:
            _recompute_branch(f['branch_id'], f['year'])
        flash(f'已移除《{f["file_name"]}》', 'success')
        return redirect(url_for('branch_detail', branch_id=f['branch_id'], year=year, tab='files'))
    conn.close()
    flash('文件不存在', 'error')
    return redirect(url_for('attach', year=year))


# ---------- 告警 ----------
@app.route('/alerts')
def alerts():
    year = current_year()
    conn = get_conn()
    rows = conn.execute(
        "SELECT a.*, b.name branch_name, b.secretary_name, b.secretary_email "
        "FROM alerts a JOIN branches b ON b.id=a.branch_id WHERE a.year=? AND a.resolved=0 "
        "ORDER BY b.sort, b.id, a.id", (year,)).fetchall()
    conn.close()
    groups, order = {}, []
    for r in rows:
        if r['branch_id'] not in groups:
            groups[r['branch_id']] = dict(branch_name=r['branch_name'],
                                          secretary=r['secretary_name'],
                                          email=r['secretary_email'], items=[])
            order.append(r['branch_id'])
        groups[r['branch_id']]['items'].append(dict(r))
    return render_template('alerts.html', groups=[groups[i] for i in order])


@app.route('/alerts/resolve/<int:aid>', methods=['POST'])
def alert_resolve(aid):
    year = current_year()
    conn = get_conn()
    conn.execute("UPDATE alerts SET resolved=1 WHERE id=?", (aid,))
    conn.commit()
    conn.close()
    flash('已标记为处理', 'success')
    return _redirect_back('alerts', year=year)


@app.route('/alerts/resolve_branch/<int:bid>', methods=['POST'])
def alert_resolve_branch(bid):
    year = current_year()
    conn = get_conn()
    conn.execute("UPDATE alerts SET resolved=1 WHERE branch_id=? AND year=?", (bid, year))
    conn.commit()
    conn.close()
    flash('该支部告警已全部标记为处理', 'success')
    return _redirect_back('alerts', year=year)


# ---------- 邮件 ----------
@app.route('/email/<int:branch_id>')
def email_preview(branch_id):
    year = current_year()
    draft = emailer.build_branch_email(branch_id, year)
    conn = get_conn()
    history = conn.execute(
        "SELECT * FROM emails WHERE branch_id=? AND year=? ORDER BY id DESC LIMIT 10",
        (branch_id, year)).fetchall()
    conn.close()
    return render_template('email.html', branch_id=branch_id, draft=draft, history=history)


@app.route('/email/send', methods=['POST'])
def email_send():
    year = current_year()
    branch_id = request.form.get('branch_id', type=int)
    to = (request.form.get('to_email') or '').strip()
    subject = request.form.get('subject') or ''
    body = request.form.get('body') or ''

    sent, msg = emailer.send_mail(to, subject, body)
    emailer.save_email_record(branch_id, year, to, subject, body, sent)
    flash(msg, 'success' if sent else 'info')
    return redirect(url_for('email_preview', branch_id=branch_id, year=year))


# ---------- 系统设置 ----------
@app.route('/settings', methods=['GET', 'POST'])
def settings():
    year = current_year()
    if request.method == 'POST':
        if request.form.get('form') == 'smtp':
            cfg = {
                'host': request.form.get('host', '').strip(),
                'port': int(request.form.get('port') or 465),
                'user': request.form.get('user', '').strip(),
                'password': request.form.get('password', '').strip(),
                'from': request.form.get('from', '').strip(),
                'ssl': bool(request.form.get('ssl')),
            }
            if not cfg['password']:
                old = emailer.load_smtp_config()
                cfg['password'] = old.get('password', '')
            emailer.save_smtp_config(cfg)
            flash('邮件服务器配置已保存', 'success')
        elif request.form.get('form') == 'rules':
            conn = get_conn()
            for r in conn.execute("SELECT * FROM check_rules").fetchall():
                enabled = 1 if request.form.get(f'enabled_{r["id"]}') else 0
                try:
                    mc = max(1, int(request.form.get(f'min_{r["id"]}', r['min_count'])))
                except ValueError:
                    mc = r['min_count']
                conn.execute("UPDATE check_rules SET enabled=?, min_count=? WHERE id=?",
                             (enabled, mc, r['id']))
            conn.commit()
            conn.close()
            checker.compute_all(year)
            flash('核查规则已更新，并已按新规则重算', 'success')
        elif request.form.get('form') == 'reviewer':
            name = (request.form.get('reviewer_name') or '').strip() or '组织员'
            set_setting('reviewer_name', name)
            flash(f'改判人已设置为：{name}', 'success')
        return redirect(url_for('settings', year=year))

    conn = get_conn()
    rules = conn.execute("SELECT * FROM check_rules ORDER BY sort").fetchall()
    cc_rules = content_checker.load_rules(conn, only_enabled=False)
    conn.close()
    cfg = emailer.load_smtp_config()
    cc_loc = {'checks|': '动态核查（总览）'}
    for key, title in vm.INFO_META:
        cc_loc['info|' + key] = '党支部情况 / ' + title
    for key, title in vm.ACT_META:
        cc_loc['acts|' + key] = '党支部活动记录 / ' + title
    for key, title in vm.SUMMARY_META:
        cc_loc['summary|' + key] = '党支部工作情况汇总 / ' + title
    return render_template('settings.html', rules=rules, cfg=cfg, cc_rules=cc_rules,
                           cc_loc=cc_loc,
                           reviewer_name=get_setting('reviewer_name', '组织员'))


@app.route('/content_rules/toggle/<int:rid>', methods=['POST'])
def content_rule_toggle(rid):
    conn = get_conn()
    conn.execute("UPDATE content_rules SET enabled=CASE WHEN enabled=1 THEN 0 ELSE 1 END WHERE id=?",
                 (rid,))
    conn.commit()
    conn.close()
    flash('已更新该条核查规则的启用状态', 'success')
    return _redirect_back('settings', year=current_year())


@app.route('/content_rules/edit/<int:rid>', methods=['POST'])
def content_rule_edit(rid):
    short = (request.form.get('short') or '').strip()
    title = (request.form.get('title') or '').strip()
    sug = (request.form.get('suggestion') or '').strip()
    conn = get_conn()
    row = conn.execute("SELECT * FROM content_rules WHERE id=?", (rid,)).fetchone()
    if row:
        conn.execute(
            "UPDATE content_rules SET short=?, title=?, suggestion=? WHERE id=?",
            (short or row['short'], title or row['title'], sug, rid))
        conn.commit()
        flash('已保存规则内容', 'success')
    conn.close()
    return _redirect_back('settings', year=current_year())


@app.route('/content_rules/import', methods=['POST'])
def content_rule_import():
    """从《自查对照表》docx 更新 / 新增规则原文。"""
    year = current_year()
    file = request.files.get('file')
    path = (request.form.get('file_path') or '').strip()
    src = None
    if file and file.filename:
        if not file.filename.lower().endswith('.docx'):
            flash('请上传 .docx 格式的对照表', 'error')
            return redirect(url_for('settings', year=year))
        src = os.path.join(UPLOAD_DIR, 'rules_' + datetime.datetime.now().strftime('%Y%m%d%H%M%S') +
                           '_' + os.path.basename(file.filename))
        file.save(src)
    elif path and os.path.exists(path) and path.lower().endswith('.docx'):
        src = path
    if not src:
        flash('请上传对照表 .docx，或填写有效的本机文件路径', 'error')
        return redirect(url_for('settings', year=year))
    try:
        updated, added, err = content_checker.import_rules_from_docx(src)
        if err:
            flash('导入失败：' + err, 'error')
        else:
            content_checker.compute_all(year)
            flash(f'对照表导入完成：更新 {updated} 条、新增 {added} 条，并已重算内容核查', 'success')
    except Exception as e:
        flash('导入失败：%s' % e, 'error')
    return redirect(url_for('settings', year=year))


@app.route('/settings/remove_demo', methods=['POST'])
def remove_demo():
    year = current_year()
    conn = get_conn()
    rows = conn.execute("SELECT id FROM branches WHERE code='SAMPLE'").fetchall()
    for r in rows:
        for t in ('activities', 'self_checks', 'alerts', 'manual_files', 'emails',
                  'manual_sections', 'content_checks', 'req_checks'):
            conn.execute(f"DELETE FROM {t} WHERE branch_id=?", (r['id'],))
        conn.execute("DELETE FROM branches WHERE id=?", (r['id'],))
    conn.commit()
    conn.close()
    flash('已删除“样例演示”支部' if rows else '没有找到样例演示支部', 'success' if rows else 'info')
    return redirect(url_for('settings', year=year))


if __name__ == '__main__':
    # 默认只在本机（127.0.0.1）可访问，避免 Windows 防火墙弹窗；需要局域网共享时设环境变量 HOST=0.0.0.0
    host = os.environ.get('HOST', '127.0.0.1')
    port = int(os.environ.get('PORT', '5050'))
    app.run(host=host, port=port, debug=False)
