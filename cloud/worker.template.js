// 回声表决器 · Cloudflare Worker + KV 版
// 页面与接口同源，路由与本地 server.py 保持一致；数据存 Workers KV。

const HTML = decode("__HTML_B64__");
const QR = decode("__QR_B64__");
const SEED = JSON.parse(decode("__SEED_B64__"));
const ID_CHARS = "abcdefghijkmnpqrstuvwxyz23456789";
const CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
const CATEGORIES = ["活动", "经费", "制度", "选题"];

function decode(b64) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new TextDecoder().decode(bytes);
}
function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}
function fail(status, message, code) {
  return json({ ok: false, message, ...(code ? { code } : {}) }, status);
}
function page(status = 200) {
  return new Response(HTML, {
    status,
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" },
  });
}
function rid(chars, n) {
  const buf = new Uint32Array(n);
  crypto.getRandomValues(buf);
  let s = "";
  for (let i = 0; i < n; i++) s += chars[buf[i] % chars.length];
  return s;
}
function clean(value, limit) {
  return String(value == null ? "" : value).trim().slice(0, limit);
}

async function seedIfNeeded(env) {
  if (await env.KV.get("meta:seeded")) return;
  const entries = SEED.keys || [];
  for (let i = 0; i < entries.length; i += 20) {
    await Promise.all(entries.slice(i, i + 20).map((e) => env.KV.put(e.key, e.value)));
  }
  await env.KV.put("meta:seeded", "1");
}

async function listKeys(env, prefix) {
  let keys = [];
  let cursor;
  do {
    const res = await env.KV.list({ prefix, cursor });
    keys = keys.concat(res.keys.map((k) => k.name));
    cursor = res.list_complete ? null : res.cursor;
  } while (cursor);
  return keys;
}

async function readMany(env, keys) {
  const values = await Promise.all(keys.map((k) => env.KV.get(k, "json")));
  return values.filter(Boolean);
}

async function getPoll(env, id) {
  const poll = await env.KV.get("poll:" + id, "json");
  if (!poll) return null;
  if (poll.status === "voting" && Date.now() >= poll.deadline) {
    poll.status = "closed";
    poll.closedAt = poll.deadline;
    await env.KV.put("poll:" + id, JSON.stringify(poll));
  }
  return poll;
}

// KV 的 list 索引是最终一致的，刚写入的记录可能查不到，
// 因此把本次请求刚写入的记录通过 extra 合并进来，保证提交后立刻可见。
async function votesOf(env, id, extra) {
  const keys = await listKeys(env, "vote:" + id + ":");
  const votes = await readMany(env, keys);
  return votes.concat(extra || []).sort((a, b) => a.createdAt - b.createdAt);
}

async function commentsOf(env, id, extra) {
  const keys = await listKeys(env, "comment:" + id + ":");
  const list = await readMany(env, keys);
  return list.concat(extra || []).sort((a, b) => a.createdAt - b.createdAt);
}

function judge(counts) {
  const total = counts.reduce((a, b) => a + b, 0);
  if (!total) return { empty: true, tie: false, winners: [], minority: [] };
  const top = Math.max(...counts);
  const winners = counts.map((c, i) => (c === top ? i : -1)).filter((i) => i >= 0);
  const positive = counts.filter((c) => c > 0);
  if (new Set(positive).size === 1) {
    return {
      empty: false, tie: true, winners: [],
      minority: counts.map((c, i) => (c > 0 ? i : -1)).filter((i) => i >= 0),
    };
  }
  const low = Math.min(...positive);
  return {
    empty: false, tie: false, winners,
    minority: counts.map((c, i) => (c > 0 && c === low ? i : -1)).filter((i) => i >= 0),
  };
}

async function payload(env, poll, device = "", extras = {}) {
  const options = poll.options;
  const votes = await votesOf(env, poll.id, extras.votes);
  const counts = options.map(() => 0);
  for (const v of votes) if (v.optionIndex >= 0 && v.optionIndex < counts.length) counts[v.optionIndex]++;
  const total = counts.reduce((a, b) => a + b, 0);
  const result = judge(counts);
  const data = {
    id: poll.id, title: poll.title, description: poll.description, options,
    category: poll.category, deadline: poll.deadline, status: poll.status,
    createdAt: poll.createdAt, closedAt: poll.closedAt || null, demo: !!poll.demo,
    counts, total, participants: total,
    percent: counts.map((c) => (total ? Math.round((c * 1000) / total) / 10 : 0)),
    result,
    hasVoted: !!(device && votes.find((v) => v.deviceId === device)),
  };
  if (poll.status === "closed") {
    data.reasons = total
      ? votes
          .filter((v) => result.minority.includes(v.optionIndex))
          .map((v) => ({
            id: v.id, nickname: v.nickname,
            optionIndex: v.optionIndex, option: options[v.optionIndex] || "",
            reason: v.reason, createdAt: v.createdAt,
          }))
      : [];
    data.comments = (await commentsOf(env, poll.id, extras.comments)).map((c) => ({
      id: c.id, content: c.content, nickname: c.nickname,
      replyTo: c.replyTo || null, createdAt: c.createdAt,
    }));
  }
  return data;
}

async function listPolls(env) {
  const keys = await listKeys(env, "poll:");
  const polls = await readMany(env, keys);
  polls.sort((a, b) => b.createdAt - a.createdAt);
  const items = [];
  for (const poll of polls.slice(0, 30)) {
    const fresh = (await getPoll(env, poll.id)) || poll;
    const data = await payload(env, fresh);
    delete data.reasons;
    delete data.comments;
    items.push(data);
  }
  return items;
}

async function api(request, env, path, url) {
  if (path === "/api/health") return json({ ok: true, time: Date.now() });

  if (path === "/api/polls") {
    if (request.method === "GET") {
      const items = await listPolls(env);
      return json({
        ok: true,
        polls: items,
        summary: {
          voting: items.filter((i) => i.status === "voting").length,
          closed: items.filter((i) => i.status === "closed").length,
          participants: items.reduce((a, i) => a + i.participants, 0),
        },
      });
    }
    if (request.method === "POST") {
      const body = await request.json().catch(() => ({}));
      const title = clean(body.title, 80);
      if (!title) return fail(400, "请填写议题标题");
      const options = [];
      for (const item of Array.isArray(body.options) ? body.options : []) {
        const text = clean(item, 60);
        if (text && !options.includes(text)) options.push(text);
      }
      if (options.length < 2) return fail(400, "至少需要两个不同的选项");
      if (options.length > 8) return fail(400, "选项最多八个");
      const deadline = Number(body.deadline) || 0;
      if (deadline <= Date.now()) return fail(400, "截止时间需要晚于当前时间");
      const id = rid(ID_CHARS, 8);
      const adminCode = rid(CODE_CHARS, 6);
      const poll = {
        id, title,
        description: clean(body.description, 800),
        options,
        category: CATEGORIES.includes(body.category) ? body.category : "活动",
        deadline, status: "voting", adminCode,
        createdAt: Date.now(), closedAt: null, demo: false,
      };
      await env.KV.put("poll:" + id, JSON.stringify(poll));
      return json({ ok: true, poll: await payload(env, poll), link: "/p/" + id, adminCode }, 201);
    }
  }

  const single = path.match(/^\/api\/polls\/([A-Za-z0-9]+)$/);
  if (single && request.method === "GET") {
    const poll = await getPoll(env, single[1]);
    if (!poll) return fail(404, "链接已失效，没有找到这场表决", "NOT_FOUND");
    return json({ ok: true, poll: await payload(env, poll, url.searchParams.get("device") || "") });
  }

  const action = path.match(/^\/api\/polls\/([A-Za-z0-9]+)\/(votes|comments|close)$/);
  if (action && request.method === "POST") {
    const [, id, kind] = action;
    const body = await request.json().catch(() => ({}));
    const poll = await getPoll(env, id);
    if (!poll) return fail(404, "链接已失效，没有找到这场表决", "NOT_FOUND");
    const device = clean(body.deviceId, 64);

    if (kind === "votes") {
      const reason = clean(body.reason, 500);
      if (!reason) return fail(400, "请写下你的投票理由");
      if (!device) return fail(400, "缺少设备标识，请刷新页面后重试");
      const optionIndex = Number(body.optionIndex);
      if (!Number.isInteger(optionIndex) || optionIndex < 0 || optionIndex >= poll.options.length) {
        return fail(400, "选项不存在");
      }
      if (poll.status === "closed") return fail(409, "本次表决已结束，无法再提交", "CLOSED");
      const key = "vote:" + id + ":" + device;
      if (await env.KV.get(key)) {
        return fail(409, "你已参与过本次表决，一台设备只能投一次", "ALREADY_VOTED");
      }
      const vote = {
        id: rid(ID_CHARS, 12), deviceId: device, optionIndex,
        reason, nickname: clean(body.nickname, 20), createdAt: Date.now(),
      };
      await env.KV.put(key, JSON.stringify(vote));
      return json({ ok: true, poll: await payload(env, poll, device, { votes: [vote] }) });
    }

    if (kind === "comments") {
      const content = clean(body.content, 300);
      if (!content) return fail(400, "留言内容不能为空");
      if (poll.status !== "closed") return fail(403, "表决结束后才会开放讨论", "NOT_CLOSED");
      const replyTo = clean(body.replyTo, 24) || null;
      if (replyTo) {
        const votes = await votesOf(env, id);
        const comments = await commentsOf(env, id);
        const ok = votes.some((v) => v.id === replyTo) || comments.some((c) => c.id === replyTo);
        if (!ok) return fail(400, "被回复的内容不存在");
      }
      const now = Date.now();
      const cid = rid(ID_CHARS, 12);
      const comment = {
        id: cid, content, nickname: clean(body.nickname, 20),
        replyTo, createdAt: now,
      };
      await env.KV.put("comment:" + id + ":" + now + "-" + cid, JSON.stringify(comment));
      return json({ ok: true, poll: await payload(env, poll, device, { comments: [comment] }) });
    }

    const code = clean(body.adminCode, 12).toUpperCase();
    if (!code) return fail(400, "请填写发起人管理码");
    if (String(poll.adminCode || "").toUpperCase() !== code) {
      return fail(403, "管理码不正确，无法结束表决", "BAD_CODE");
    }
    if (poll.status !== "closed") {
      poll.status = "closed";
      poll.closedAt = Date.now();
      await env.KV.put("poll:" + id, JSON.stringify(poll));
    }
    return json({ ok: true, poll: await payload(env, poll) });
  }

  return fail(404, "接口不存在");
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    try {
      if (!env.KV) return fail(500, "缺少 KV 绑定，请检查部署配置");
      await seedIfNeeded(env);
      if (path.startsWith("/api/")) return await api(request, env, path, url);
      if (path === "/vendor/qrcode.js") {
        return new Response(QR, {
          headers: { "Content-Type": "application/javascript; charset=utf-8", "Cache-Control": "no-cache" },
        });
      }
      if (url.pathname === "/favicon.ico") return new Response(null, { status: 204 });
      if (path === "/" || path === "/new" || path === "/help" || /^\/[sp]\/[A-Za-z0-9]+$/.test(path)) return page();
      return page(404);
    } catch (e) {
      return fail(500, "服务内部错误，请稍后重试");
    }
  },
};
