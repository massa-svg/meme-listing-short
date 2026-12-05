"""Discord Webhook への通知。URL が未設定なら標準出力に出すだけ。"""
import requests

from . import config as C


def send(text: str, url: str = None):
    url = url if url is not None else C.DISCORD_WEBHOOK_URL
    print(text, flush=True)
    if not url:
        return
    for i in range(0, len(text), 1900):
        try:
            requests.post(url, json={'content': text[i:i + 1900]}, timeout=15)
        except Exception as e:  # noqa: BLE001 - 通知の失敗で本体を止めない
            print(f'discord error: {e!r}', flush=True)
