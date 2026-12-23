# -*- coding: utf-8 -*-
"""邮件引擎：按支部不足生成针对性提醒邮件（逾期项 + 建议动作 + 即将到期提醒）。"""
import os
import json
import datetime
from db import get_conn, now_str, SMTP_CONFIG_PATH


RULE_ADVICE = {
    'branch_committee': '每月至少召开一次支委会，会议记录需写清时间、地点、主持人、记录人、应到实到和主要内容。',
    'party_member_meeting': '每季度至少召开一次党员大会，记录需写清议题和表决情况。',
    'party_group_meeting': '每月召开党小组会并记录。',
    'party_class': '每年至少组织一次党课；书记年度专题党课建议在 6 月底前完成。',
    'org_life_meeting': '每年至少召开一次组织生活会，记录需包含对照检查和整改措施。',
    'democratic_review': '每年开展一次民主评议党员，可与组织生活会合并进行，但记录中需体现“民主评议”内容。',
    'theme_day': '每月开展一次主题党日或主题实践活动并记录。',
}

UNIT_TEXT = {'month': '每月 1 次', 'quarter': '每季度 1 次', 'year': '每年 1 次'}


def load_smtp_config():
    if not os.path.exists(SMTP_CONFIG_PATH):
        return {}
    try:
        with open(SMTP_CONFIG_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def save_smtp_config(cfg):
    os.makedirs(os.path.dirname(SMTP_CONFIG_PATH), exist_ok=True)
    with open(SMTP_CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def smtp_ready():
    cfg = load_smtp_config()
    return bool(cfg.get('host') and cfg.get('user') and cfg.get('password'))


def send_mail(to, subject, body):
    """按 data/smtp.json 发送；未配置则返回草稿。返回 (sent: bool, msg: str)。"""
    cfg = load_smtp_config()
    if not (cfg.get('host') and cfg.get('user') and to):
        return False, 'SMTP 未配置或收件人邮箱为空，已保存为草稿'
    import smtplib
    from email.mime.text import MIMEText
    from email.header import Header
    m = MIMEText(body, 'plain', 'utf-8')
    m['Subject'] = Header(subject, 'utf-8')
    m['From'] = cfg.get('from') or cfg['user']
    m['To'] = to
    try:
        port = int(cfg.get('port', 465))
        if cfg.get('ssl', True):
            s = smtplib.SMTP_SSL(cfg['host'], port, timeout=20)
        else:
            s = smtplib.SMTP(cfg['host'], port, timeout=20)
        s.login(cfg['user'], cfg.get('password', ''))
        s.sendmail(m['From'], [to], m.as_string())
        s.quit()
        return True, '已发送'
    except Exception as e:
        return False, f'发送失败：{e}'


def _resolve(conn, rule_key):
    """返回 (显示名, 建议动作, 频率说明)。"""
    if rule_key.startswith('task_'):
        tid = rule_key.split('_', 1)[1]
        row = conn.execute("SELECT * FROM task_items WHERE id=?", (tid,)).fetchone()
        if row:
            return row['title'], row['suggestion'] or '请对照党委工作要点尽快落实并记录。', '党委任务'
        return rule_key, '请对照党委工作要点尽快落实并记录。', '党委任务'
    row = conn.execute("SELECT * FROM check_rules WHERE key=?", (rule_key,)).fetchone()
    if row:
        freq = UNIT_TEXT.get(row['unit'], '')
        if row['min_count'] and row['min_count'] > 1:
            freq = freq.replace('1 次', f'{row["min_count"]} 次')
        return row['name'], RULE_ADVICE.get(rule_key, '请按要求补录相关记录。'), freq
    return rule_key, '请按要求补录相关记录。', ''


def build_branch_email(branch_id, year, today=None):
    """返回 dict: to_email / subject / body / item_count / soon_count / branch_name。"""
    if today is None:
        today = datetime.date.today()
    conn = get_conn()
    branch = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    overdue = conn.execute(
        "SELECT * FROM self_checks WHERE branch_id=? AND year=? AND status='逾期' "
        "ORDER BY unit='task', period_index, id", (branch_id, year)).fetchall()
    soon = conn.execute(
        "SELECT * FROM self_checks WHERE branch_id=? AND year=? AND status='进行中' "
        "ORDER BY unit='task', period_index, id", (branch_id, year)).fetchall()
    conn.close()

    # 内容核查（对照《自查对照表》）未满足项
    try:
        import content_checker
        content_bad = content_checker.failing_items(branch_id, year)
        content_pend = content_checker.pending_count(branch_id, year)
    except Exception:
        content_bad, content_pend = [], 0

    # 党委要求（要点与任务页粘贴的核查要求）未落实 / 时间不符
    try:
        import req_checker
        req_bad = req_checker.failing_items(branch_id, year)
        req_pend = req_checker.pending_count(branch_id, year)
    except Exception:
        req_bad, req_pend = [], 0

    name = (branch['secretary_name'] or '').strip() or '书记'
    subject = f"【党建提醒】{branch['name']} {year} 年度工作手册待补事项"

    lines = [f"{name}老师：", ""]
    if overdue or content_bad or req_bad:
        lines.append(f"您好！对照党委要求和《党支部工作手册》填写规范，截至 {today.isoformat()}，"
                     "贵支部还有以下事项需要补齐：")
        lines.append("")
    if overdue:
        groups, order = {}, []
        for it in overdue:
            disp, advice, freq = _resolve_safe(it['rule_key'])
            gk = disp
            if gk not in groups:
                groups[gk] = dict(freq=freq, advice=advice, items=[])
                order.append(gk)
            groups[gk]['items'].append(it)
        cn = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十']
        for i, gk in enumerate(order):
            g = groups[gk]
            head = f"{cn[i] if i < len(cn) else i + 1}、{gk}"
            if g['freq']:
                head += f"（应{g['freq']}）"
            lines.append(head)
            for it in g['items']:
                lines.append(f"    · {it['period_label']}：{it['evidence']}")
            lines.append("")
        lines.append("建议动作：")
        seen = set()
        n = 1
        for gk in order:
            adv = groups[gk]['advice']
            if adv not in seen:
                lines.append(f"  {n}. {adv}")
                seen.add(adv)
                n += 1
        lines.append("")
        lines.append("如相关活动已经开展、只是记录未及时填写，请直接补录即可；"
                     "如确因工作安排尚未开展，请说明原因并尽快安排。")
    if content_bad:
        lines.append("")
        lines.append("对照《2026年度党支部工作手册自查对照表》，以下内容要求尚未满足：")
        lines.append("")
        for i, it in enumerate(content_bad, 1):
            lines.append(f"{i}. 【{it['group_name']}】{it['short']}")
            if it.get('auto_detail'):
                lines.append(f"    情况：{it['auto_detail']}")
            req = (it.get('title') or '').replace('\n', ' ').strip()
            if len(req) > 140:
                req = req[:140] + '……'
            if req:
                lines.append(f"    要求：{req}")
            if it.get('suggestion'):
                lines.append(f"    建议：{it['suggestion']}")
        lines.append("")
    if content_pend:
        lines.append(f"另有 {content_pend} 项内容核查正在由组织员人工核对，结论会另行反馈。")
    if req_bad:
        lines.append("")
        lines.append("对照党委要求，以下工作尚未落实或时间不符合要求：")
        lines.append("")
        for i, it in enumerate(req_bad, 1):
            label = '未落实' if it['status'] == '未落实' else '时间不符'
            text = (it.get('text') or '').replace('\n', ' ').strip()
            if len(text) > 90:
                text = text[:90] + '……'
            lines.append(f"{i}. 【{label}】{text}")
            lines.append(f"    要求时间：{req_checker.window_text(it)}")
            if it.get('auto_detail'):
                lines.append(f"    情况：{it['auto_detail']}")
            lines.append("    建议：按党委要求的时间开展并在大红本中记录；"
                         "如已开展但记录未写，请补录并注明实际时间。")
        lines.append("")
    if req_pend:
        lines.append(f"另有 {req_pend} 项党委要求正在由组织员人工核对，结论会另行反馈。")
    if not overdue and not content_bad and not req_bad:
        lines.append(f"经核查，贵支部《党支部工作手册》截至 {today.isoformat()} "
                     "各项规定动作均已按期完成，感谢配合。")

    if soon:
        lines.append("")
        lines.append("另外，以下事项本周期尚未到期，也请提前安排：")
        for it in soon[:12]:
            disp, advice, freq = _resolve_safe(it['rule_key'])
            lines.append(f"    · {disp}（{it['period_label']}）：{it['evidence']}")

    lines += ["", "党委组织员", today.isoformat()]

    return {
        'to_email': branch['secretary_email'] or '',
        'subject': subject,
        'body': "\n".join(lines),
        'item_count': len(overdue),
        'soon_count': len(soon),
        'content_count': len(content_bad),
        'content_pend': content_pend,
        'req_count': len(req_bad),
        'req_pend': req_pend,
        'branch_name': branch['name'],
    }


def _resolve_safe(rule_key):
    conn = get_conn()
    try:
        return _resolve(conn, rule_key)
    finally:
        conn.close()


def save_email_record(branch_id, year, to, subject, body, sent):
    conn = get_conn()
    conn.execute(
        "INSERT INTO emails(branch_id, year, to_email, subject, body, status, created_at, sent_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (branch_id, year, to, subject, body, 'sent' if sent else 'draft',
         now_str(), now_str() if sent else None))
    conn.commit()
    conn.close()
