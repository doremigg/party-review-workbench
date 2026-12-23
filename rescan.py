# -*- coding: utf-8 -*-
"""重新解析已挂接的手册文件（补齐「手册章节」内容）。

适用场景：升级后，旧版本挂接的手册只解析了活动记录，需要补上
「党支部情况 / 活动记录分类 / 工作情况汇总」这些章节内容时运行一次。

用法（在项目目录下）：
    py rescan.py            # 重新解析所有年度
    py rescan.py 2026       # 只处理指定年度
"""
import json
import os
import sys

import checker
import content_checker
import req_checker
import parser as docx_parser
from db import get_conn, init_db, now_str


def rescan(year=None):
    init_db()  # 确保表结构是最新的
    conn = get_conn()
    sql = "SELECT * FROM manual_files WHERE parse_status='ok'"
    args = []
    if year:
        sql += " AND year=?"
        args.append(year)
    sql += " ORDER BY branch_id, year, id"
    rows = conn.execute(sql, args).fetchall()

    latest = {}
    for r in rows:
        latest[(r['branch_id'], r['year'])] = r  # 每个支部每年只取最新一份

    done = 0
    for (branch_id, y), f in latest.items():
        path = f['file_path']
        if not path or not os.path.exists(path):
            print('跳过（文件不在本机）：%s' % path)
            continue
        res = docx_parser.parse_docx(path, year_default=y)
        conn.execute("DELETE FROM activities WHERE branch_id=? AND year=?", (branch_id, y))
        for a in res['activities']:
            conn.execute(
                "INSERT INTO activities(branch_id, year, file_id, type, act_date, act_year, act_month, "
                "place, host, recorder, should_num, actual_num, topic, speaker, attendees, leave_note, body) "
                "VALUES(:branch_id,:year,:file_id,:type,:act_date,:act_year,:act_month,:place,:host,:recorder,"
                ":should_num,:actual_num,:topic,:speaker,:attendees,:leave_note,:body)",
                dict(a, branch_id=branch_id, year=y, file_id=None))
        conn.execute("DELETE FROM manual_sections WHERE branch_id=? AND year=?", (branch_id, y))
        sections = res.get('sections') or {}
        for key, data in sections.items():
            conn.execute(
                "INSERT INTO manual_sections(branch_id, year, key, data, updated_at) VALUES(?,?,?,?,?)",
                (branch_id, y, key, json.dumps(data, ensure_ascii=False), now_str()))
        conn.execute(
            "UPDATE manual_files SET parse_detail=?, member_count=? WHERE id=?",
            (f'解析成功：活动 {len(res["activities"])} 条、党员 {len(res["members"])} 名、'
             f'手册章节 {len(sections)} 项', len(res['members']), f['id']))
        conn.commit()
        checker.compute_branch(branch_id, y)
        c = content_checker.compute_branch(branch_id, y)
        r = req_checker.compute_branch(branch_id, y)
        done += 1
        print('已重新解析：%s（支部 %s，%s 年度，章节 %d 项；内容核查 符合 %d / 不符合 %d / 待确认 %d；'
              '党委要求 已落实 %d / 时间不符 %d / 未落实 %d）'
              % (f['file_name'], branch_id, y, len(sections), c['ok'], c['bad'], c['pend'],
                 r['ok'], r['late'], r['miss']))
    conn.close()
    print('共处理 %d 份手册' % done)


if __name__ == '__main__':
    rescan(int(sys.argv[1]) if len(sys.argv) > 1 else None)
