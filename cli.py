# -*- coding: utf-8 -*-
"""命令行入口：供「在 Agent 里自然对话下命令」时调用，与 Web 界面共享同一个数据库。

用法示例：
  py cli.py branches
  py cli.py check                      # 重算全部支部
  py cli.py check --branch T03 --year 2026
  py cli.py alerts --year 2026
  py cli.py email T03 --year 2026      # 生成邮件草稿
  py cli.py email T03 --send           # 直接发送（需已配置 data/smtp.json）
  py cli.py attach "C:\某支部大红本.docx" T03 --year 2026
  py cli.py reset --yes                # 清空重建（仅 8 个教师支部）
"""
import os
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
import checker
import content_checker
import req_checker
import emailer
import parser as docx_parser


def resolve_branch(conn, ref):
    if ref.isdigit():
        return conn.execute("SELECT * FROM branches WHERE id=?", (int(ref),)).fetchone()
    return conn.execute("SELECT * FROM branches WHERE code=? OR name=?", (ref, ref)).fetchone()


def _print_overdue(branch_id, year):
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT * FROM self_checks WHERE branch_id=? AND year=? AND status='逾期' ORDER BY id",
        (branch_id, year)).fetchall()
    for r in rows:
        name = r['rule_key']
        print(f"    - [{r['period_label']}] {name}：{r['evidence']}")
    conn.close()


def cmd_branches(args):
    conn = db.get_conn()
    for b in conn.execute("SELECT * FROM branches ORDER BY COALESCE(sort, 999), id"):
        k = b.keys()
        g = lambda f: (b[f] if f in k and b[f] not in (None, '') else '—')
        print(f"{b['id']:>3}  {b['code'] or '--':<6}  {b['name']}"
              f"  书记={b['secretary_name'] or '未填'}  副书记={g('deputy_secretary')}"
              f"  组织={g('org_member')}  宣传={g('propaganda_member')}  纪检={g('discipline_member')}"
              f"  人数={g('member_total')}  邮箱={b['secretary_email'] or '未填'}"
              f"  党小组={'有' if b['has_group'] else '无'}")
    conn.close()


def cmd_check(args):
    year = args.year
    if args.branch:
        conn = db.get_conn()
        b = resolve_branch(conn, args.branch)
        conn.close()
        if not b:
            print("未找到支部：", args.branch)
            return
        s = checker.compute_branch(b['id'], year)
        c = content_checker.compute_branch(b['id'], year)
        r = req_checker.compute_branch(b['id'], year)
        print(f"{b['name']}（{year}）：共 {s['total']} 项，达标 {s['passed']}，逾期 {s['overdue']}，告警 {s['alerts']}")
        print(f"内容核查：符合 {c['ok']}，不符合 {c['bad']}，待确认 {c['pend']}，不涉及 {c['na']}")
        print(f"党委要求：已落实 {r['ok']}，时间不符 {r['late']}，未落实 {r['miss']}，待确认 {r['pend']}，未到期 {r['soon']}")
        if s['overdue']:
            _print_overdue(b['id'], year)
    else:
        conn = db.get_conn()
        names = {r['id']: r['name'] for r in conn.execute("SELECT id, name FROM branches")}
        conn.close()
        res = checker.compute_all(year)
        content_checker.compute_all(year)
        req_checker.compute_all(year)
        if not res:
            print("还没有支部提交手册，无可核查内容。")
        for s in res:
            flag = "⚠" if s['overdue'] else "✓"
            print(f"{flag} {names.get(s['branch_id'], s['branch_id'])}："
                  f"达标 {s['passed']}/{s['total']}，逾期 {s['overdue']}，告警 {s['alerts']}")


def cmd_alerts(args):
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT a.id, a.message, b.name FROM alerts a JOIN branches b ON b.id=a.branch_id "
        "WHERE a.year=? AND a.resolved=0 ORDER BY b.id, a.id", (args.year,)).fetchall()
    conn.close()
    if not rows:
        print("无未处理告警。")
        return
    for r in rows:
        print(f"[{r['name']}] {r['message']}  (告警id={r['id']})")


def cmd_email(args):
    conn = db.get_conn()
    b = resolve_branch(conn, args.branch)
    conn.close()
    if not b:
        print("未找到支部：", args.branch)
        return
    d = emailer.build_branch_email(b['id'], args.year)
    print(f"收件人: {d['to_email'] or '(未填书记邮箱，需先在 Web 编辑支部补全)'}")
    print(f"主题: {d['subject']}")
    print("-" * 46)
    print(d['body'])
    print("-" * 46)
    if args.send:
        sent, msg = emailer.send_mail(d['to_email'], d['subject'], d['body'])
        emailer.save_email_record(b['id'], args.year, d['to_email'], d['subject'], d['body'], sent)
        print("发送结果:", msg)


def cmd_attach(args):
    path = args.file
    if not os.path.exists(path):
        print("文件不存在：", path)
        return
    conn = db.get_conn()
    b = resolve_branch(conn, args.branch)
    if not b:
        conn.close()
        print("未找到支部：", args.branch)
        return
    year = args.year
    res = docx_parser.parse_docx(path, year_default=year)
    conn.execute("DELETE FROM activities WHERE branch_id=? AND year=?", (b['id'], year))
    for a in res['activities']:
        conn.execute(
            "INSERT INTO activities(branch_id, year, file_id, type, act_date, act_year, act_month, "
            "place, host, recorder, should_num, actual_num, topic, speaker, attendees, leave_note, body) "
            "VALUES(:branch_id,:year,:file_id,:type,:act_date,:act_year,:act_month,:place,:host,:recorder,"
            ":should_num,:actual_num,:topic,:speaker,:attendees,:leave_note,:body)",
            dict(a, branch_id=b['id'], year=year, file_id=None))
    conn.execute("DELETE FROM manual_sections WHERE branch_id=? AND year=?", (b['id'], year))
    sections = res.get('sections') or {}
    for key, data in sections.items():
        conn.execute(
            "INSERT INTO manual_sections(branch_id, year, key, data, updated_at) VALUES(?,?,?,?,?)",
            (b['id'], year, key, json.dumps(data, ensure_ascii=False), db.now_str()))
    conn.execute(
        "INSERT INTO manual_files(branch_id, year, file_path, file_name, uploaded_at, parse_status, "
        "parse_detail, member_count) VALUES(?,?,?,?,?,?,?,?)",
        (b['id'], year, path, os.path.basename(path), db.now_str(), 'ok',
         f'解析成功：活动 {len(res["activities"])} 条、党员 {len(res["members"])} 名、'
         f'手册章节 {len(sections)} 项',
         len(res['members'])))
    conn.commit()
    conn.close()
    s = checker.compute_branch(b['id'], year)
    c = content_checker.compute_branch(b['id'], year)
    r = req_checker.compute_branch(b['id'], year)
    print(f"已挂接 {os.path.basename(path)} → {b['name']}（{year}）：解析活动 {len(res['activities'])} 条、"
          f"党员 {len(res['members'])} 名、手册章节 {len(sections)} 项；"
          f"重算后达标 {s['passed']}/{s['total']}，逾期 {s['overdue']}；"
          f"内容核查 符合 {c['ok']}、不符合 {c['bad']}、待确认 {c['pend']}；"
          f"党委要求 已落实 {r['ok']}、时间不符 {r['late']}、未落实 {r['miss']}")


def cmd_reset(args):
    if not args.yes:
        print("该命令会清空现有全部数据并重建（仅保留 8 个教师支部占位）。确认请加 --yes。")
        return
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    db.init_db()
    print("已重置为干净状态：仅 8 个教师支部，无样例数据。")


def main():
    p = argparse.ArgumentParser(prog='cli.py', description='党委组织员核查工作台 命令行')
    sub = p.add_subparsers(dest='cmd')

    sub.add_parser('branches', help='列出所有支部')
    sp = sub.add_parser('check', help='重算核查（默认全部支部）')
    sp.add_argument('--branch')
    sp.add_argument('--year', type=int, default=2026)
    sp = sub.add_parser('alerts', help='列出未处理告警')
    sp.add_argument('--year', type=int, default=2026)
    sp = sub.add_parser('email', help='生成/发送某支部提醒邮件')
    sp.add_argument('branch')
    sp.add_argument('--year', type=int, default=2026)
    sp.add_argument('--send', action='store_true')
    sp = sub.add_parser('attach', help='挂接大红本文件并核查')
    sp.add_argument('file')
    sp.add_argument('branch')
    sp.add_argument('--year', type=int, default=2026)
    sp = sub.add_parser('reset', help='清空重建（仅 8 个教师支部）')
    sp.add_argument('--yes', action='store_true')

    args = p.parse_args()
    if not args.cmd:
        p.print_help()
        return
    db.init_db()  # 保证表结构是最新的
    {
        'branches': cmd_branches,
        'check': cmd_check,
        'alerts': cmd_alerts,
        'email': cmd_email,
        'attach': cmd_attach,
        'reset': cmd_reset,
    }[args.cmd](args)


if __name__ == '__main__':
    main()
