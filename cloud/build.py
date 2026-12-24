# -*- coding: utf-8 -*-
"""把前端资源与本地 SQLite 数据注入 Worker 模板，生成可直接上传的 worker.js。"""
import base64
import json
import os
import sqlite3

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)


def b64_bytes(path):
    with open(path, 'rb') as fh:
        return base64.b64encode(fh.read()).decode('ascii')


def b64_text(text):
    return base64.b64encode(text.encode('utf-8')).decode('ascii')


def seed_keys():
    conn = sqlite3.connect(os.path.join(ROOT, 'data.db'))
    conn.row_factory = sqlite3.Row
    keys = []

    for row in conn.execute('SELECT * FROM poll ORDER BY created_at'):
        keys.append({
            'key': 'poll:' + row['id'],
            'value': json.dumps({
                'id': row['id'],
                'title': row['title'],
                'description': row['description'],
                'options': json.loads(row['options']),
                'category': row['category'],
                'deadline': row['deadline'],
                'status': row['status'],
                'adminCode': row['admin_code'],
                'createdAt': row['created_at'],
                'closedAt': row['closed_at'],
                'demo': bool(row['demo']),
            }, ensure_ascii=False),
        })

    for row in conn.execute('SELECT * FROM vote ORDER BY created_at'):
        keys.append({
            'key': 'vote:%s:%s' % (row['poll_id'], row['device_id']),
            'value': json.dumps({
                'id': row['id'],
                'deviceId': row['device_id'],
                'optionIndex': row['option_index'],
                'reason': row['reason'],
                'nickname': row['nickname'],
                'createdAt': row['created_at'],
            }, ensure_ascii=False),
        })

    for row in conn.execute('SELECT * FROM comment ORDER BY created_at'):
        keys.append({
            'key': 'comment:%s:%s-%s' % (row['poll_id'], row['created_at'], row['id']),
            'value': json.dumps({
                'id': row['id'],
                'content': row['content'],
                'nickname': row['nickname'],
                'replyTo': row['reply_to'],
                'createdAt': row['created_at'],
            }, ensure_ascii=False),
        })

    conn.close()
    return keys


def main():
    template = open(os.path.join(BASE, 'worker.template.js'), encoding='utf-8').read()
    seed = {'keys': seed_keys()}

    out = template.replace('__HTML_B64__', b64_bytes(os.path.join(ROOT, 'public', 'index.html')))
    out = out.replace('__QR_B64__', b64_bytes(os.path.join(ROOT, 'public', 'vendor', 'qrcode.js')))
    out = out.replace('__SEED_B64__', b64_text(json.dumps(seed, ensure_ascii=False)))

    target = os.path.join(BASE, 'worker.js')
    with open(target, 'w', encoding='utf-8') as fh:
        fh.write(out)
    print('worker.js %.1f KB，初始数据 %d 条' % (os.path.getsize(target) / 1024, len(seed['keys'])))


if __name__ == '__main__':
    main()
