# -*- coding: utf-8 -*-
"""用 Cloudflare API 部署 Worker + KV，不依赖 Node/wrangler。

用法：
  set CF_ACCOUNT_ID=...
  set CF_API_TOKEN=...
  python cloud/deploy.py
"""
import json
import os
import re
import sys
import uuid
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ACCOUNT = os.environ.get('CF_ACCOUNT_ID', '').strip()
TOKEN = os.environ.get('CF_API_TOKEN', '').strip()
SCRIPT = 'echo-vote'
NAMESPACE = 'echo-vote'
ROOT = 'https://api.cloudflare.com/client/v4'


class ApiError(RuntimeError):
    def __init__(self, message, status, body):
        super().__init__(message)
        self.status = status
        self.body = body


def call(method, path, payload=None, raw=None, content_type=None):
    data = raw if raw is not None else (json.dumps(payload).encode('utf-8') if payload is not None else None)
    req = urllib.request.Request(ROOT + path, data=data, method=method)
    req.add_header('Authorization', 'Bearer ' + TOKEN)
    req.add_header('Content-Type', content_type or 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return json.loads(res.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', 'replace')
        raise ApiError('%s %s -> %s %s' % (method, path, e.code, body[:600]), e.code, body)


def ensure_namespace():
    listed = call('GET', '/accounts/%s/storage/kv/namespaces?per_page=100' % ACCOUNT)
    for item in listed.get('result') or []:
        if item.get('title') == NAMESPACE:
            print('复用 KV 命名空间:', item['id'])
            return item['id']
    created = call('POST', '/accounts/%s/storage/kv/namespaces' % ACCOUNT, {'title': NAMESPACE})
    nsid = created['result']['id']
    print('已创建 KV 命名空间:', nsid)
    return nsid


def ensure_subdomain():
    try:
        res = call('GET', '/accounts/%s/workers/subdomain' % ACCOUNT)
        sub = (res.get('result') or {}).get('subdomain')
        if sub:
            print('已有 workers.dev 子域:', sub)
            return sub
    except ApiError as err:
        if err.status not in (404, 403):
            raise
        print('尚未注册 workers.dev 子域，尝试自动创建…')
    candidate = os.environ.get('CF_SUBDOMAIN', '').strip() or ('echo-vote-' + uuid.uuid4().hex[:6])
    try:
        res = call('PUT', '/accounts/%s/workers/subdomain' % ACCOUNT, {'subdomain': candidate})
        sub = (res.get('result') or {}).get('subdomain') or candidate
        print('已创建 workers.dev 子域:', sub)
        return sub
    except ApiError as err:
        print('自动创建子域失败：', str(err)[:300])
        print('请到 Cloudflare 控制台 Workers 和 Pages 页面点一次「创建 workers.dev 子域」，然后重跑本脚本。')
        raise


def upload_worker(nsid):
    with open(os.path.join(BASE, 'worker.js'), 'rb') as fh:
        script = fh.read()
    metadata = {
        'main_module': 'worker.js',
        'compatibility_date': '2024-12-20',
        'bindings': [{'type': 'kv_namespace', 'name': 'KV', 'namespace_id': nsid}],
    }
    boundary = '----echo' + uuid.uuid4().hex
    chunks = []
    for name, content, ctype in (
        ('metadata', json.dumps(metadata).encode('utf-8'), 'application/json'),
        ('worker.js', script, 'application/javascript+module'),
    ):
        chunks.append(('--' + boundary + '\r\n'
                       'Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
                       'Content-Type: %s\r\n\r\n' % (name, name, ctype)).encode('utf-8'))
        chunks.append(content)
        chunks.append(b'\r\n')
    chunks.append(('--' + boundary + '--\r\n').encode('utf-8'))
    call('PUT', '/accounts/%s/workers/scripts/%s' % (ACCOUNT, SCRIPT), raw=b''.join(chunks),
         content_type='multipart/form-data; boundary=' + boundary)
    print('Worker 脚本已上传:', SCRIPT)


def enable_route():
    for method in ('POST', 'PUT'):
        try:
            call(method, '/accounts/%s/workers/scripts/%s/subdomain' % (ACCOUNT, SCRIPT), {'enabled': True})
            print('已开启 workers.dev 访问')
            return
        except ApiError as err:
            if method == 'PUT':
                print('开启子域失败（可能需要在控制台点一次）:', str(err)[:300])
                return


def main():
    if not ACCOUNT or not TOKEN:
        print('缺少 CF_ACCOUNT_ID 或 CF_API_TOKEN')
        sys.exit(1)
    nsid = ensure_namespace()
    sub = ensure_subdomain()
    upload_worker(nsid)
    enable_route()
    url = 'https://%s.%s.workers.dev' % (SCRIPT, sub)
    print('\n部署完成：\n' + url)
    if not re.match(r'^[a-z0-9-]+$', SCRIPT):
        print('提示：脚本名含非法字符')


if __name__ == '__main__':
    main()
