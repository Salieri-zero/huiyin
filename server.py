# -*- coding: utf-8 -*-
"""回声表决器 · 轻量后端服务

只用 Python 标准库（http.server + sqlite3）实现：
  - 托管 public/ 下的静态页面，前端路由回退到 index.html
  - 提供第 5.2 节约定的五个接口
  - 数据落盘到同目录 data.db，同一链接的投票在多台设备间合并

启动：python server.py [端口]
"""

import json
import mimetypes
import os
import random
import re
import sqlite3
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(BASE, 'public')
DB_PATH = os.path.join(BASE, 'data.db')
PORT = 8765

ID_CHARS = 'abcdefghijkmnpqrstuvwxyz23456789'
CODE_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
CATEGORIES = ('活动', '经费', '制度', '选题')
MAX_BODY = 128 * 1024


def now_ms():
    return int(time.time() * 1000)


# --------------------------------------------------------------------------
# 数据库
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS poll (
  id          TEXT PRIMARY KEY,
  title       TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  options     TEXT NOT NULL,
  category    TEXT NOT NULL DEFAULT '活动',
  deadline    INTEGER NOT NULL,
  status      TEXT NOT NULL DEFAULT 'voting',
  admin_code  TEXT NOT NULL,
  created_at  INTEGER NOT NULL,
  closed_at   INTEGER,
  demo        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vote (
  id           TEXT PRIMARY KEY,
  poll_id      TEXT NOT NULL REFERENCES poll(id) ON DELETE CASCADE,
  option_index INTEGER NOT NULL,
  reason       TEXT NOT NULL,
  nickname     TEXT NOT NULL DEFAULT '',
  device_id    TEXT NOT NULL,
  created_at   INTEGER NOT NULL,
  UNIQUE (poll_id, device_id)
);
CREATE TABLE IF NOT EXISTS comment (
  id         TEXT PRIMARY KEY,
  poll_id    TEXT NOT NULL REFERENCES poll(id) ON DELETE CASCADE,
  content    TEXT NOT NULL,
  nickname   TEXT NOT NULL DEFAULT '',
  device_id  TEXT NOT NULL DEFAULT '',
  reply_to   TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vote_poll ON vote(poll_id);
CREATE INDEX IF NOT EXISTS idx_comment_poll ON comment(poll_id);
"""


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def gen_id(conn, chars=ID_CHARS, size=8):
    while True:
        pid = ''.join(random.choice(chars) for _ in range(size))
        row = conn.execute('SELECT 1 FROM poll WHERE id = ?', (pid,)).fetchone()
        if not row:
            return pid


def init_db():
    conn = connect()
    conn.executescript(SCHEMA)
    conn.commit()
    if conn.execute('SELECT COUNT(*) FROM poll').fetchone()[0] == 0:
        seed(conn)
    conn.close()


def seed(conn):
    """写入三场演示表决，覆盖已结算 / 平票 / 进行中三种情形。"""
    day = 24 * 3600 * 1000
    base = now_ms()

    polls = [
        {
            'id': 'k7m2x9fa',
            'title': '元旦班级活动定在哪里？',
            'description': '班费有限，先定地点再排流程。三个选项都可以，主要看愿意走多远、愿意花多少。',
            'options': ['近郊露营基地', '市区桌游馆', '沉浸式剧本杀'],
            'category': '活动',
            'deadline': base - 26 * 3600 * 1000,
            'admin_code': 'K7F3Q2',
            'votes': [
                (0, '车程一小时能接受，露营可以自己带吃的，人均最省。', '陈叙', 'dev-jan-1', 52 * 3600 * 1000),
                (0, '室外活动不用担心场地闷，拍照也好看。', '林一', 'dev-jan-2', 51 * 3600 * 1000),
                (0, '去年在室内待了一整天，这次想换个环境。', '', 'dev-jan-3', 50 * 3600 * 1000),
                (0, '露营基地有现成的天幕，不用自己搭。', '周雨', 'dev-jan-4', 47 * 3600 * 1000),
                (0, '人多的话露营场地更宽松，不会挤。', '', 'dev-jan-5', 44 * 3600 * 1000),
                (0, '预算够，露营基地一人一百出头。', '何岸', 'dev-jan-6', 40 * 3600 * 1000),
                (1, '天气太冷，室外待不住，桌游馆有暖气。', '沈知', 'dev-jan-7', 46 * 3600 * 1000),
                (1, '桌游馆人均八十，比露营便宜。', '', 'dev-jan-8', 43 * 3600 * 1000),
                (1, '不用管天气和装备，组织成本最低。', '苏木', 'dev-jan-9', 41 * 3600 * 1000),
                (1, '桌游馆可以按小时订，人不到齐也能开始。', '', 'dev-jan-10', 38 * 3600 * 1000),
                (2, '剧本杀六人起本，我们班正好够，平时凑不齐人。', '许清', 'dev-jan-11', 36 * 3600 * 1000),
                (2, '一次四小时，比露营一整天更好安排。', '', 'dev-jan-12', 34 * 3600 * 1000),
                (2, '剧本杀需要全员参与，比桌游更公平，不会有人闲着。', '孟舟', 'dev-jan-13', 30 * 3600 * 1000),
            ],
            'comments': [
                ('露营确实人均最低，但十二月晚上太冷了，得看天气预报再定。', '陈叙', 'dev-jan-1', None, 22 * 3600 * 1000),
                ('剧本杀我们人够，但得提前预约，晚了没有场次。', '许清', 'dev-jan-11', None, 20 * 3600 * 1000),
            ],
        },
        {
            'id': 'q3v8n5wt',
            'title': '队服经费：全员均摊还是班费出？',
            'description': '队服一套 128 元，共 24 人。班费结余 2600 元，还要留一部分给期末活动。',
            'options': ['全员均摊', '班费统一出'],
            'category': '经费',
            'deadline': base - 72 * 3600 * 1000,
            'admin_code': 'M4T8Y6',
            'votes': [
                (0, '班费要留到期末，队服属于个人物品，均摊更合理。', '陈叙', 'dev-uni-1', 80 * 3600 * 1000),
                (0, '人均五十多块，不算负担，大家也更珍惜自己的衣服。', '沈知', 'dev-uni-2', 78 * 3600 * 1000),
                (0, '班费统一出的话，没参加比赛的同学也要出钱，不公平。', '何岸', 'dev-uni-3', 76 * 3600 * 1000),
                (1, '班费本来就是大家的，用在这种集体项目上才叫班费。', '林一', 'dev-uni-4', 79 * 3600 * 1000),
                (1, '有人经济上确实紧张，均摊会让个别同学为难。', '苏木', 'dev-uni-5', 75 * 3600 * 1000),
                (1, '队服是代表班级的，不是私人衣服，公费更说得通。', '周雨', 'dev-uni-6', 74 * 3600 * 1000),
            ],
            'comments': [
                ('如果班费出，是不是要限定只给参赛的人做？这点得先讲清楚。', '陈叙', 'dev-uni-1', None, 70 * 3600 * 1000),
            ],
        },
        {
            'id': 'r9c4t6yb',
            'title': '小组作业用哪种协作方式？',
            'description': '四人一组，两周交一次。上次全靠群里喊人，最后一天才合稿，这次想先把节奏定下来。',
            'options': ['每周线下碰头一次', '在线文档异步推进', '两周一次复盘会'],
            'category': '制度',
            'deadline': base + 2 * day,
            'admin_code': 'R2W9D5',
            'votes': [
                (0, '线下半小时能把分工说清楚，比在群里刷一百条消息快。', '陈叙', 'dev-grp-1', 6 * 3600 * 1000),
                (0, '有固定的时间点，大家不容易拖。', '', 'dev-grp-2', 5 * 3600 * 1000),
                (1, '课表不一样，线下很难凑齐，异步更现实。', '沈知', 'dev-grp-3', 4 * 3600 * 1000),
                (2, '两周一次复盘，能发现问题又不占太多时间。', '林一', 'dev-grp-4', 3 * 3600 * 1000),
                (2, '复盘会可以顺便定下一轮分工，一次会议解决两件事。', '何岸', 'dev-grp-5', 2 * 3600 * 1000),
            ],
            'comments': [],
        },
    ]

    for p in polls:
        conn.execute(
            'INSERT INTO poll (id, title, description, options, category, deadline, status, admin_code, created_at, closed_at, demo)'
            ' VALUES (?,?,?,?,?,?,?,?,?,?,1)',
            (
                p['id'], p['title'], p['description'], json.dumps(p['options'], ensure_ascii=False),
                p['category'], p['deadline'], 'closed' if p['deadline'] < now_ms() else 'voting',
                p['admin_code'], p['deadline'] - 4 * day,
                p['deadline'] if p['deadline'] < now_ms() else None,
            ),
        )
        for idx, reason, nick, dev, ago in p['votes']:
            conn.execute(
                'INSERT INTO vote (id, poll_id, option_index, reason, nickname, device_id, created_at)'
                ' VALUES (?,?,?,?,?,?,?)',
                (gen_id(conn, size=12), p['id'], idx, reason, nick, dev, now_ms() - ago),
            )
        for content, nick, dev, reply, ago in p['comments']:
            conn.execute(
                'INSERT INTO comment (id, poll_id, content, nickname, device_id, reply_to, created_at)'
                ' VALUES (?,?,?,?,?,?,?)',
                (gen_id(conn, size=12), p['id'], content, nick, dev, reply, now_ms() - ago),
            )
    conn.commit()


# --------------------------------------------------------------------------
# 业务逻辑
# --------------------------------------------------------------------------
def fetch_poll(conn, pid):
    row = conn.execute('SELECT * FROM poll WHERE id = ?', (pid,)).fetchone()
    if not row:
        return None
    if row['status'] == 'voting' and now_ms() >= row['deadline']:
        conn.execute(
            "UPDATE poll SET status = 'closed', closed_at = ? WHERE id = ? AND status = 'voting'",
            (row['deadline'], pid),
        )
        conn.commit()
        row = conn.execute('SELECT * FROM poll WHERE id = ?', (pid,)).fetchone()
    return row


def judge(counts):
    """按第 2.5 节的规则判定结论与回声范围。"""
    total = sum(counts)
    if total == 0:
        return {'empty': True, 'tie': False, 'winners': [], 'minority': []}
    top = max(counts)
    winners = [i for i, c in enumerate(counts) if c == top]
    positive = [c for c in counts if c > 0]
    if len(set(positive)) == 1:
        # 所有有票选项票数相同：不标注胜出方，各方依据全部展示
        return {'empty': False, 'tie': True, 'winners': [],
                'minority': [i for i, c in enumerate(counts) if c > 0]}
    low = min(positive)
    return {'empty': False, 'tie': False, 'winners': winners,
            'minority': [i for i, c in enumerate(counts) if c > 0 and c == low]}


def poll_payload(conn, row, device=''):
    options = json.loads(row['options'])
    counts = [0] * len(options)
    for r in conn.execute(
        'SELECT option_index, COUNT(*) AS c FROM vote WHERE poll_id = ? GROUP BY option_index',
        (row['id'],),
    ):
        if 0 <= r['option_index'] < len(options):
            counts[r['option_index']] = r['c']
    total = sum(counts)
    closed = row['status'] == 'closed'
    result = judge(counts)

    data = {
        'id': row['id'],
        'title': row['title'],
        'description': row['description'],
        'options': options,
        'category': row['category'],
        'deadline': row['deadline'],
        'status': row['status'],
        'createdAt': row['created_at'],
        'closedAt': row['closed_at'],
        'demo': bool(row['demo']),
        'counts': counts,
        'total': total,
        'participants': total,
        'percent': [round(c * 100.0 / total, 1) if total else 0 for c in counts],
        'result': result,
        'hasVoted': False,
    }

    if device:
        data['hasVoted'] = bool(conn.execute(
            'SELECT 1 FROM vote WHERE poll_id = ? AND device_id = ?', (row['id'], device)
        ).fetchone())

    if closed:
        reasons = []
        if total > 0:
            for r in conn.execute(
                'SELECT * FROM vote WHERE poll_id = ? ORDER BY created_at ASC', (row['id'],)
            ):
                if r['option_index'] in result['minority']:
                    reasons.append({
                        'id': r['id'],
                        'nickname': r['nickname'],
                        'optionIndex': r['option_index'],
                        'option': options[r['option_index']] if r['option_index'] < len(options) else '',
                        'reason': r['reason'],
                        'createdAt': r['created_at'],
                    })
        data['reasons'] = reasons
        data['comments'] = [
            {
                'id': c['id'],
                'content': c['content'],
                'nickname': c['nickname'],
                'replyTo': c['reply_to'],
                'createdAt': c['created_at'],
            }
            for c in conn.execute(
                'SELECT * FROM comment WHERE poll_id = ? ORDER BY created_at ASC', (row['id'],)
            )
        ]
    return data


def list_payload(conn, row):
    data = poll_payload(conn, row)
    data.pop('reasons', None)
    data.pop('comments', None)
    return data


def clean_text(value, limit):
    return re.sub(r'\s+$', '', str(value or '').strip())[:limit]


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = 'EchoVote/2.0'
    protocol_version = 'HTTP/1.1'

    # ---------- 基础工具 ----------
    def log_message(self, fmt, *args):
        try:
            sys.stdout.write('%s  %s\n' % (time.strftime('%H:%M:%S'), fmt % args))
            sys.stdout.flush()
        except Exception:
            pass

    def send_body(self, status, body, content_type, cache='no-store'):
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_json(self, payload, status=200):
        self.send_body(status, json.dumps(payload, ensure_ascii=False),
                       'application/json; charset=utf-8')

    def fail(self, status, message, code=None):
        body = {'ok': False, 'message': message}
        if code:
            body['code'] = code
        self.send_json(body, status)

    def read_json(self):
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > MAX_BODY:
            self.fail(413, '提交内容过大')
            return None
        try:
            return json.loads(self.rfile.read(length).decode('utf-8') or '{}')
        except Exception:
            self.fail(400, '请求内容格式不正确')
            return None

    # ---------- 路由 ----------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip('/') or '/'
            query = parse_qs(parsed.query)

            if path == '/api/health':
                return self.send_json({'ok': True, 'time': now_ms()})
            if path == '/api/polls':
                return self.api_list()
            m = re.match(r'^/api/polls/([A-Za-z0-9]+)$', path)
            if m:
                return self.api_get(m.group(1), (query.get('device') or [''])[0])
            if path.startswith('/api/'):
                return self.fail(404, '接口不存在')
            return self.serve_static(parsed.path)
        except Exception:
            traceback.print_exc()
            self.fail(500, '服务内部错误，请稍后重试')

    def do_POST(self):
        try:
            path = urlparse(self.path).path.rstrip('/') or '/'
            body = self.read_json()
            if body is None:
                return
            if path == '/api/polls':
                return self.api_create(body)
            m = re.match(r'^/api/polls/([A-Za-z0-9]+)/(votes|comments|close)$', path)
            if not m:
                return self.fail(404, '接口不存在')
            pid, action = m.group(1), m.group(2)
            if action == 'votes':
                return self.api_vote(pid, body)
            if action == 'comments':
                return self.api_comment(pid, body)
            return self.api_close(pid, body)
        except Exception:
            traceback.print_exc()
            self.fail(500, '服务内部错误，请稍后重试')

    # ---------- 接口实现 ----------
    def api_list(self):
        conn = connect()
        try:
            rows = conn.execute(
                'SELECT * FROM poll ORDER BY created_at DESC LIMIT 30'
            ).fetchall()
            items = []
            for r in rows:
                fresh = fetch_poll(conn, r['id']) or r
                items.append(list_payload(conn, fresh))
            voting = [i['id'] for i in items if i['status'] == 'voting']
            closed = [i['id'] for i in items if i['status'] == 'closed']
            self.send_json({
                'ok': True,
                'polls': items,
                'summary': {
                    'voting': len(voting),
                    'closed': len(closed),
                    'participants': sum(i['participants'] for i in items),
                },
            })
        finally:
            conn.close()

    def api_get(self, pid, device):
        conn = connect()
        try:
            row = fetch_poll(conn, pid)
            if not row:
                return self.fail(404, '链接已失效，没有找到这场表决', 'NOT_FOUND')
            self.send_json({'ok': True, 'poll': poll_payload(conn, row, device)})
        finally:
            conn.close()

    def api_create(self, body):
        title = clean_text(body.get('title'), 80)
        if not title:
            return self.fail(400, '请填写议题标题')
        description = clean_text(body.get('description'), 800)

        raw_options = body.get('options') or []
        if not isinstance(raw_options, list):
            return self.fail(400, '选项格式不正确')
        options = []
        for item in raw_options:
            text = clean_text(item, 60)
            if text and text not in options:
                options.append(text)
        if len(options) < 2:
            return self.fail(400, '至少需要两个不同的选项')
        if len(options) > 8:
            return self.fail(400, '选项最多八个')

        category = body.get('category') if body.get('category') in CATEGORIES else '活动'
        try:
            deadline = int(body.get('deadline') or 0)
        except (TypeError, ValueError):
            deadline = 0
        if deadline <= now_ms():
            return self.fail(400, '截止时间需要晚于当前时间')

        conn = connect()
        try:
            pid = gen_id(conn)
            code = ''.join(random.choice(CODE_CHARS) for _ in range(6))
            conn.execute(
                'INSERT INTO poll (id, title, description, options, category, deadline, status, admin_code, created_at)'
                " VALUES (?,?,?,?,?,?,'voting',?,?)",
                (pid, title, description, json.dumps(options, ensure_ascii=False),
                 category, deadline, code, now_ms()),
            )
            conn.commit()
            row = conn.execute('SELECT * FROM poll WHERE id = ?', (pid,)).fetchone()
            self.send_json({
                'ok': True,
                'poll': poll_payload(conn, row),
                'link': '/p/' + pid,
                'adminCode': code,
            }, 201)
        finally:
            conn.close()

    def api_vote(self, pid, body):
        reason = clean_text(body.get('reason'), 500)
        if not reason:
            return self.fail(400, '请写下你的投票理由')
        device = clean_text(body.get('deviceId'), 64)
        if not device:
            return self.fail(400, '缺少设备标识，请刷新页面后重试')
        nickname = clean_text(body.get('nickname'), 20)
        try:
            option_index = int(body.get('optionIndex'))
        except (TypeError, ValueError):
            return self.fail(400, '请选择一个选项')

        conn = connect()
        try:
            row = fetch_poll(conn, pid)
            if not row:
                return self.fail(404, '链接已失效，没有找到这场表决', 'NOT_FOUND')
            options = json.loads(row['options'])
            if not 0 <= option_index < len(options):
                return self.fail(400, '选项不存在')
            if row['status'] == 'closed':
                return self.fail(409, '本次表决已结束，无法再提交', 'CLOSED')

            try:
                conn.execute(
                    'INSERT INTO vote (id, poll_id, option_index, reason, nickname, device_id, created_at)'
                    ' VALUES (?,?,?,?,?,?,?)',
                    (gen_id(conn, size=12), pid, option_index, reason, nickname, device, now_ms()),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                return self.fail(409, '你已参与过本次表决，一台设备只能投一次', 'ALREADY_VOTED')

            row = conn.execute('SELECT * FROM poll WHERE id = ?', (pid,)).fetchone()
            self.send_json({'ok': True, 'poll': poll_payload(conn, row, device)})
        finally:
            conn.close()

    def api_comment(self, pid, body):
        content = clean_text(body.get('content'), 300)
        if not content:
            return self.fail(400, '留言内容不能为空')
        device = clean_text(body.get('deviceId'), 64)
        nickname = clean_text(body.get('nickname'), 20)
        reply_to = clean_text(body.get('replyTo'), 24) or None

        conn = connect()
        try:
            row = fetch_poll(conn, pid)
            if not row:
                return self.fail(404, '链接已失效，没有找到这场表决', 'NOT_FOUND')
            if row['status'] != 'closed':
                return self.fail(403, '表决结束后才会开放讨论', 'NOT_CLOSED')
            if reply_to:
                exists = conn.execute(
                    'SELECT 1 FROM comment WHERE id = ? AND poll_id = ?', (reply_to, pid)
                ).fetchone() or conn.execute(
                    'SELECT 1 FROM vote WHERE id = ? AND poll_id = ?', (reply_to, pid)
                ).fetchone()
                if not exists:
                    return self.fail(400, '被回复的内容不存在')

            conn.execute(
                'INSERT INTO comment (id, poll_id, content, nickname, device_id, reply_to, created_at)'
                ' VALUES (?,?,?,?,?,?,?)',
                (gen_id(conn, size=12), pid, content, nickname, device, reply_to, now_ms()),
            )
            conn.commit()
            row = conn.execute('SELECT * FROM poll WHERE id = ?', (pid,)).fetchone()
            self.send_json({'ok': True, 'poll': poll_payload(conn, row, device)})
        finally:
            conn.close()

    def api_close(self, pid, body):
        code = clean_text(body.get('adminCode'), 12).upper()
        if not code:
            return self.fail(400, '请填写发起人管理码')
        conn = connect()
        try:
            row = fetch_poll(conn, pid)
            if not row:
                return self.fail(404, '链接已失效，没有找到这场表决', 'NOT_FOUND')
            if row['admin_code'].upper() != code:
                return self.fail(403, '管理码不正确，无法结束表决', 'BAD_CODE')
            if row['status'] != 'closed':
                conn.execute(
                    "UPDATE poll SET status = 'closed', closed_at = ? WHERE id = ?", (now_ms(), pid)
                )
                conn.commit()
                row = conn.execute('SELECT * FROM poll WHERE id = ?', (pid,)).fetchone()
            self.send_json({'ok': True, 'poll': poll_payload(conn, row)})
        finally:
            conn.close()

    # ---------- 静态资源 ----------
    def serve_static(self, path):
        if path == '/favicon.ico':
            return self.send_body(204, b'', 'image/x-icon')

        rel = path.strip('/')
        if rel == '' or rel == 'new' or rel == 'help' or re.match(r'^[sp]/[A-Za-z0-9]+$', rel):
            return self.serve_file(os.path.join(PUBLIC, 'index.html'), 'text/html; charset=utf-8')

        target = os.path.normpath(os.path.join(PUBLIC, rel))
        if not target.startswith(PUBLIC + os.sep) or not os.path.isfile(target):
            return self.serve_file(os.path.join(PUBLIC, 'index.html'), 'text/html; charset=utf-8', 404)
        ctype = mimetypes.guess_type(target)[0] or 'application/octet-stream'
        if ctype.startswith('text/') or ctype in ('application/javascript', 'application/json'):
            ctype += '; charset=utf-8'
        self.serve_file(target, ctype)

    def serve_file(self, filepath, ctype, status=200):
        try:
            with open(filepath, 'rb') as fh:
                body = fh.read()
        except OSError:
            return self.send_body(404, '页面不存在', 'text/plain; charset=utf-8')
        self.send_body(status, body, ctype, 'no-cache')


def local_ip():
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(('8.8.8.8', 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return '127.0.0.1'


def main():
    global PORT
    if len(sys.argv) > 1:
        try:
            PORT = int(sys.argv[1])
        except ValueError:
            pass
    init_db()
    httpd = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    httpd.daemon_threads = True
    print('回声表决器已启动')
    print('  本机访问: http://127.0.0.1:%d' % PORT)
    print('  局域网访问: http://%s:%d' % (local_ip(), PORT))
    print('  数据文件: %s' % DB_PATH)
    print('按 Ctrl+C 停止服务')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n服务已停止')
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
