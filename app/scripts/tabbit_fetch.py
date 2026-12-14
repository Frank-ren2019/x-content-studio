#!/usr/bin/env python3
"""在真实 Chromium 里读 Tabbit 面板的对话内容，结果以 JSON 打到 stdout。

为什么要在浏览器里跑：web.tabbit.ai 用 curl 请求会被网关挡成 403（TLS/JS 指纹），
真浏览器能过。而且同源 fetch 自带 cookie，不用碰 x-nonce / x-signature 那些签名头。

用法：
    TABBIT_TOKEN=<登录 token> python3 tabbit_fetch.py <room_id>

输出：{"ok": true, "room_id": "...", "messages": [{"role": "...", "content": "..."}]}
"""

import json
import os
import sys

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)

JOIN_JS = """
async (room) => {
  const body = JSON.stringify({
    page_instance_id: crypto.randomUUID(),
    surface: "panel",
    supports_run_retry: true,
  });
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 25000);
  try {
    const resp = await fetch(`/api/v3/chat/rooms/${room}/join`, {
      method: "POST",
      headers: {"content-type": "application/json", "accept": "text/event-stream"},
      body,
      credentials: "include",
      signal: ctrl.signal,
    });
    if (!resp.body) {
      return {status: resp.status, text: await resp.text()};
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let acc = "";
    while (acc.length < 800000) {
      const {done, value} = await reader.read();
      if (done) break;
      acc += decoder.decode(value, {stream: true});
      if (acc.includes("event: snapshot_end")) break;
    }
    clearTimeout(timer);
    ctrl.abort();
    return {status: resp.status, text: acc};
  } catch (err) {
    return {error: String(err)};
  }
}
"""


def parse_sse(text: str) -> list[dict]:
    messages: list[dict] = []
    for block in text.split("\n\n"):
        event = None
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                data_lines.append(line[6:])
        if event != "message_history" or not data_lines:
            continue
        try:
            payload = json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            continue
        for msg in (payload.get("payload") or {}).get("messages") or []:
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            messages.append({"role": msg.get("role") or "", "content": content})
    return messages


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "缺少 room_id"}, ensure_ascii=False))
        return 2
    room_id = sys.argv[1].strip()
    token = os.environ.get("TABBIT_TOKEN", "").strip()
    if not token:
        print(json.dumps({"ok": False, "error": "缺少 TABBIT_TOKEN"}, ensure_ascii=False))
        return 2

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(json.dumps({"ok": False, "error": "当前 Python 没有安装 playwright"}, ensure_ascii=False))
        return 3

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(user_agent=UA, locale="zh-CN")
            context.add_cookies(
                [
                    {"name": name, "value": value, "domain": ".tabbit.ai", "path": "/"}
                    for name, value in (
                        ("token", token),
                        ("managed", "tab_browser"),
                        ("NEXT_LOCALE", "zh"),
                    )
                ]
            )
            page = context.new_page()
            page.goto("https://web.tabbit.ai/", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(800)
            result = page.evaluate(JOIN_JS, room_id)
            browser.close()
    except Exception as exc:  # 浏览器起不来 / 网络不通
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 4

    if "error" in result:
        print(json.dumps({"ok": False, "error": result["error"]}, ensure_ascii=False))
        return 5
    status = result.get("status")
    text = result.get("text") or ""
    if status != 200:
        head = text[:200].replace("\n", " ")
        print(json.dumps({"ok": False, "error": f"Tabbit 返回 {status}: {head}"}, ensure_ascii=False))
        return 6
    messages = parse_sse(text)
    if not messages:
        print(json.dumps({"ok": False, "error": "这个会话里没有内容"}, ensure_ascii=False))
        return 7
    print(json.dumps({"ok": True, "room_id": room_id, "messages": messages}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
