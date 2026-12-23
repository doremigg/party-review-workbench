# -*- coding: utf-8 -*-
"""大红本 docx 解析器。

抽取三类内容：
1. 活动记录（支部党员大会 / 支委会 / 党小组会 / 党课 / 集体学习 / 组织生活会 / 主题实践）
2. 党员花名册（姓名列表，兼容旧版）
3. 手册正文各章节（sections）：
   （一）党支部情况：基本情况、年度工作要点、“三会一课”年度计划、党员基本情况、
       入党申请人基本情况、党员交纳党费情况、党员集中学习培训情况
   （二）活动记录附表：组织生活会“批评与自我批评”
   （三）工作情况汇总：党支部活动情况、党支部党务公开情况、党支部年度工作总结
"""
import re
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph


def _norm(s):
    return re.sub(r'\s+', '', s or '')


def _strip_ws(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def _cell(cell):
    return _strip_ws(cell.text)


def _header_cell(cell):
    """表头单元格：去掉换行和所有空白，让“核定\n月交纳\n党费数额”这类变成一行。"""
    return re.sub(r'\s+', '', cell.text or '')


def parse_chinese_date(s):
    s = _norm(s)
    y = m = d = None
    ym = re.search(r'(20\d{2})年', s)
    if ym:
        y = int(ym.group(1))
    mm = re.search(r'(\d{1,2})月', s)
    if mm:
        m = int(mm.group(1))
    dd = re.search(r'(\d{1,2})日', s)
    if dd:
        d = int(dd.group(1))
    return y, m, d


# 标题段落 → 活动类型
def _match_type(text):
    t = _norm(text)
    if t == '支部党员大会':
        return '党员大会'
    if t in ('支部委员会会议记录', '支部委员会会议'):
        return '支委会'
    if t in ('党小组会记录', '党小组会'):
        return '党小组会'
    if t in ('党课记录', '党课'):
        return '党课'
    if t in ('集体学习讨论记录', '集体学习讨论'):
        return '集体学习'
    if t == '组织生活会' or ('组织生活会' in t and '情况' in t and len(t) <= 12):
        return '组织生活会'
    if t in ('主题实践活动记录', '主题实践活动'):
        return '主题实践'
    return None


# 章节标题（去掉空白、引号、序号后）→ sections 键
SECTION_TITLES = {
    '党支部基本情况': 'basic_info',
    '党支部年度工作要点': 'work_points',
    '党支部三会一课年度计划': 'plan',
    '党员基本情况': 'members',
    '入党申请人基本情况': 'applicants',
    '党员交纳党费情况': 'dues',
    '党员集中学习培训情况': 'training',
    '党支部活动情况': 'act_summary',
    '党支部党务公开情况': 'open_affairs',
    '党支部年度工作总结': 'year_summary',
}

_QUOTES = '“”"\'‘’「」《》'


def _key_text(t):
    t = re.sub(r'[\s\u3000]+', '', t or '')
    t = re.sub(r'^[0-9一二三四五六七八九十]+[.、．]', '', t)
    for ch in _QUOTES:
        t = t.replace(ch, '')
    return t


def _match_section(text):
    """把段落文字识别成章节标题；目录页（带一串省略号）一律不认。"""
    if not text:
        return None
    if re.search(r'[…\.．·]{3,}', text):
        return None
    k = _key_text(text)
    if not k or len(k) > 20:
        return None
    return SECTION_TITLES.get(k)


def _is_activity_table(tbl):
    if len(tbl.columns) != 6:
        return False
    try:
        first = _norm(tbl.rows[0].cells[0].text)
    except Exception:
        return False
    return first == '时间'


def _flat_cells(tbl):
    """按行遍历单元格，去重相邻重复（合并单元格），返回文本列表。"""
    flat = []
    for row in tbl.rows:
        prev = None
        for c in row.cells:
            t = _strip_ws(c.text)
            if t and t != prev:
                flat.append(t)
                prev = t
    return flat


def _get_after(flat, label, skip=1):
    """返回 label 之后第 skip 个非空且非标签的文本。"""
    label = _norm(label)
    for i, x in enumerate(flat):
        if _norm(x) == label:
            j = i + 1
            count = 0
            while j < len(flat) and count < 6:
                v = flat[j]
                if v and not _is_label(v):
                    count += 1
                    if count == skip:
                        return v
                j += 1
    return ''


_LABELS = {'时间', '地点', '主持人', '记录人', '主讲人', '主要内容', '主题内容',
           '参加人员', '请假人及原因', '列席人', '参加人数', '学习讨论：', '会议情况：',
           '应到', '实到'}


def _is_label(s):
    return _norm(s) in _LABELS


def parse_activity_table(tbl, atype, year_default):
    flat = _flat_cells(tbl)
    joined = '\n'.join(flat)

    date_raw = _get_after(flat, '时间')
    y, m, d = parse_chinese_date(date_raw)
    if y is None:
        y = year_default

    should_num = actual_num = None
    m1 = re.search(r'应到\s*(\d+)\s*人', joined)
    if m1:
        should_num = int(m1.group(1))
    m2 = re.search(r'实到\s*(\d+)\s*人', joined)
    if m2:
        actual_num = int(m2.group(1))

    topic = _get_after(flat, '主要内容') or _get_after(flat, '主题内容')
    speaker = _get_after(flat, '主讲人')
    host = _get_after(flat, '主持人')
    recorder = _get_after(flat, '记录人')
    place = _get_after(flat, '地点')
    attendees = _get_after(flat, '参加人员')
    leave = _get_after(flat, '请假人及原因')

    body = ''
    for marker in ('学习讨论：', '会议情况：', '讲课内容', '交流'):
        idx = None
        for i, x in enumerate(flat):
            if _norm(x).startswith(marker):
                idx = i
                break
        if idx is not None:
            body = '\n'.join(flat[idx:])
            break

    return {
        'type': atype,
        'act_date': date_raw,
        'act_year': y,
        'act_month': m,
        'place': place,
        'host': host,
        'recorder': recorder,
        'should_num': should_num,
        'actual_num': actual_num,
        'topic': topic,
        'speaker': speaker,
        'attendees': attendees,
        'leave_note': leave,
        'body': body[:2000],
    }


# ---------- 章节表格工具 ----------
def _rows_of(tbl):
    return [[_cell(c) for c in row.cells] for row in tbl.rows]


def _headers_of(tbl):
    return [_header_cell(c) for c in tbl.rows[0].cells]


def _row_filled(row):
    """除第一列（序号）外还有内容的行才算有数据。"""
    return any((c or '').strip() for c in row[1:])


def _grid_table(tbl, header_rows=1, skip_blank=True):
    """普通表格 → {'headers': [...], 'rows': [[...]]}"""
    rows = _rows_of(tbl)
    if not rows:
        return None
    if header_rows == 1:
        headers = _headers_of(tbl)
        data = rows[1:]
    else:
        top = _headers_of(tbl)
        second = [_header_cell(c) for c in tbl.rows[1].cells]
        headers = []
        for a, b in zip(top, second):
            headers.append(b if b and b != a else a)
        data = rows[header_rows:]
    if skip_blank:
        data = [r for r in data if _row_filled(r)]
    return {'headers': headers, 'rows': data}


def _checked_options(seg):
    """从“所属领域类别”段落里挑出打了勾的选项。"""
    out = []
    for line in seg.split('\n'):
        for m in re.finditer(r'[√☑✓■✔]\s*([^□√☑✓■✔\n]+)', line):
            v = re.sub(r'\s+', ' ', m.group(1)).strip()
            if v:
                out.append(v)
    return '；'.join(out)


_BASIC_LABELS = ['党支部名称', '党员人数', '党支部成立时间', '上一级党组织名称',
                 '所属领域类别', '党支部委员会每届执行任期', '本届委员会选举产生时间',
                 '本届党支部书记', '本届党支部副书记', '本届党支部其他委员',
                 '党小组划分情况']


def _parse_basic_lines(lines):
    """把“党支部基本情况”里的若干段落解析成键值。"""
    text = '\n'.join(lines)
    spans = []
    for lab in _BASIC_LABELS:
        for m in re.finditer(re.escape(lab), text):
            spans.append((m.start(), m.end(), lab))
    spans.sort()

    def seg(label, multiline=False):
        for i, (s, e, lab) in enumerate(spans):
            if lab != label:
                continue
            nxt = spans[i + 1][0] if i + 1 < len(spans) else len(text)
            val = text[e:nxt]
            if not multiline:
                val = val.split('\n')[0]
            return val
        return ''

    def clean(v):
        v = re.sub(r'^[ \t\u3000:：]*', '', v or '')
        return re.sub(r'\s+', ' ', v).strip()

    def single(label):
        return clean(seg(label))

    def multi(label):
        parts = [re.sub(r'\s+', ' ', x).strip() for x in seg(label, True).split('\n')]
        parts = [re.sub(r'^[ \t\u3000:：]+', '', p) for p in parts]
        return [p for p in parts if p]

    member_text = single('党员人数')
    member_text = re.sub(r'\s*名\s*$', '', member_text).strip()

    term = single('党支部委员会每届执行任期')
    term_years = re.search(r'(\d+)', term)
    term_years = int(term_years.group(1)) if term_years else None

    other = multi('本届党支部其他委员')
    groups = multi('党小组划分情况')
    groups_text = '；'.join(groups) if any(re.search(r'\d', g) for g in groups) else ''

    return {
        'name': single('党支部名称'),
        'member_text': member_text,
        'founded': single('党支部成立时间'),
        'superior': single('上一级党组织名称'),
        'field': _checked_options(seg('所属领域类别', True)),
        'term_years': term_years,
        'election_date': single('本届委员会选举产生时间'),
        'secretary': single('本届党支部书记'),
        'deputy_secretary': single('本届党支部副书记'),
        'other_members': '；'.join(other),
        'groups': groups_text,
        'raw': list(lines),
    }


def parse_docx(path, year_default=None):
    doc = Document(path)
    body = doc.element.body
    activities = []
    members = []
    sections = {}
    current_type = None
    sec_key = None
    buf = {}
    seen_years = {}

    def add_text(key, value):
        if value:
            buf.setdefault(key, []).append(value)

    for child in body.iterchildren():
        tag = child.tag.split('}')[-1]
        if tag == 'p':
            p = Paragraph(child, doc)
            t = p.text.strip()
            if not t:
                continue
            if '彩页' in _norm(t):
                continue
            style = (p.style.name or '')
            if style.startswith('Heading 1') or style == 'Title':
                sec_key = None
                current_type = None
            ttype = _match_type(t)
            if ttype:
                current_type = ttype
                sec_key = None
                continue
            key = _match_section(t)
            if key:
                sec_key = key
                current_type = None
                continue
            if sec_key == 'basic_info':
                add_text('basic_info', t)
            elif sec_key in ('work_points', 'year_summary'):
                add_text(sec_key, t)
            elif sec_key == 'plan':
                add_text('plan_note', t)
        elif tag == 'tbl':
            tbl = Table(child, doc)
            ncol = len(tbl.columns)

            # 1) 活动记录表
            if current_type and _is_activity_table(tbl):
                rec = parse_activity_table(tbl, current_type, year_default)
                # 只保留有有效日期（有月份或年份）的记录，跳过空白模板
                if rec['act_month'] is not None or rec['act_year'] is not None:
                    activities.append(rec)
                    if rec['act_year']:
                        seen_years[rec['act_year']] = seen_years.get(rec['act_year'], 0) + 1
                continue

            # 2) 组织生活会的“批评与自我批评”附表
            if current_type == '组织生活会' and ncol == 3:
                head = _norm(' '.join(c.text for c in tbl.rows[0].cells))
                if '自我批评' in head:
                    grid = _grid_table(tbl)
                    if grid and grid['rows']:
                        sections['criticism'] = grid
                    continue

            # 3) 章节表格
            if sec_key == 'members' and ncol == 12:
                grid = _grid_table(tbl)
                if grid:
                    sections['members'] = grid
                    for row in grid['rows']:
                        name = (row[1] if len(row) > 1 else '').strip()
                        if name and not name.isdigit() and name != '姓名':
                            members.append(name)
                continue
            if sec_key == 'applicants' and ncol >= 10:
                grid = _grid_table(tbl)
                if grid:
                    sections['applicants'] = grid
                continue
            if sec_key == 'dues' and ncol >= 10:
                grid = _grid_table(tbl, header_rows=2)
                if grid:
                    sections['dues'] = grid
                continue
            if sec_key == 'training' and ncol == 6:
                grid = _grid_table(tbl)
                if grid:
                    if 'training' in sections:
                        sections['training']['rows'].extend(grid['rows'])
                    else:
                        sections['training'] = grid
                continue
            if sec_key == 'plan' and ncol == 4:
                rows = _rows_of(tbl)
                data = rows
                if rows and _norm(rows[0][0]).startswith('时间'):
                    data = rows[1:]
                plan = sections.setdefault('plan', {'rows': [], 'note': ''})
                for r in data:
                    if not _row_filled(r):
                        continue
                    plan['rows'].append({
                        'quarter': re.sub(r'\s+', '', r[0]),
                        'month': re.sub(r'\s+', '', r[1]),
                        'form': re.sub(r'\s+', ' ', r[2]).strip(),
                        'content': re.sub(r'\s+', ' ', r[3]).strip(),
                    })
                continue
            if sec_key in ('act_summary', 'open_affairs') and ncol == 5:
                grid = _grid_table(tbl)
                if grid:
                    sections[sec_key] = grid
                continue
            if sec_key in ('work_points', 'year_summary'):
                for row in tbl.rows:
                    for c in row.cells:
                        add_text(sec_key, _strip_ws(c.text))
                continue

            # 4) 兜底：任何 12 列表格都当作党员花名册（兼容旧版）
            if ncol == 12:
                for row in tbl.rows[1:]:
                    cells = [_cell(c) for c in row.cells]
                    name = cells[1].strip() if len(cells) > 1 else ''
                    if name and name.isdigit() is False and name not in ('姓名',):
                        members.append(name)

    if 'basic_info' in buf:
        sections['basic_info'] = _parse_basic_lines(buf['basic_info'])
    for key in ('work_points', 'year_summary'):
        if key in buf:
            sections[key] = {'text': '\n'.join(buf[key])}
    if 'plan' in sections or 'plan_note' in buf:
        plan = sections.setdefault('plan', {'rows': [], 'note': ''})
        note = ' '.join(buf.get('plan_note', []))
        plan['note'] = re.sub(r'\s+', ' ', note).strip()

    if year_default is None and seen_years:
        year_default = max(seen_years, key=seen_years.get)

    return {'activities': activities, 'members': members, 'year': year_default,
            'sections': sections}
