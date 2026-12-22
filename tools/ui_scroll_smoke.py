"""离屏验证聊天区滚动跟随（第五轮 UI 修正）。

检查：
1. 流式追加 token 时，如果用户在底部，滚动条跟随到底部；
2. 用户手动往上翻后，新增 token 不再强制拉回底部；
3. 用户滚回底部后，自动跟随恢复；
4. 切换会话 / 重新显示对话页时，停在最新消息。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402


def pump(app, times: int = 8) -> None:
    for _ in range(times):
        app.processEvents()


def main() -> int:
    app = QApplication.instance() or QApplication([])
    import perchlm.ui.pages.chat_page as cp
    from perchlm.core.chat import ChatMessage
    from perchlm.core.config import AppConfig
    from perchlm.core.hardware import HardwareRecommendationEngine

    tmp = tempfile.mkdtemp(prefix="perchlm_scroll_")
    cp.DEFAULT_APP_HOME = Path(tmp)
    page = cp.ChatPage(AppConfig(), lambda: None, HardwareRecommendationEngine(), extension_center=None)
    page.resize(900, 640)
    page.show()
    pump(app)
    s = page._get_session()
    s.messages.append(ChatMessage(role="user", content="问题\n" * 60))
    s.messages.append(ChatMessage(role="assistant", content="回答\n" * 160))
    page._request_session_id = s.session_id
    page._request_token = 7
    page._request_in_flight = True
    page._chat_stick_bottom = True
    page._render_chat()
    pump(app)

    bar = page.chat_display.verticalScrollBar()
    results = {}
    results["max_initial"] = bar.maximum()
    results["at_bottom_initial"] = bar.value() >= bar.maximum() - 4

    # 1) 在底部时追加 token：应跟随到底
    page._on_token("追加正文。" * 80, 7)
    pump(app)
    results["follow_after_token"] = bar.value() >= bar.maximum() - 4

    # 2) 用户往上翻：valueChanged 应把粘底状态置 False；再追加不拉回
    bar.setValue(0)
    pump(app)
    results["stick_after_user_scroll_up"] = page._chat_stick_bottom
    before = bar.value()
    page._on_token("又追加一段。" * 80, 7)
    pump(app)
    results["user_scroll_up_preserved"] = bar.value() <= before + 2
    results["still_not_stick"] = page._chat_stick_bottom is False

    # 3) 用户滚回底部：恢复跟随
    bar.setValue(bar.maximum())
    pump(app)
    results["stick_after_back_to_bottom"] = page._chat_stick_bottom
    page._on_token("再追加。" * 80, 7)
    pump(app)
    results["follow_again"] = bar.value() >= bar.maximum() - 4

    # 4) 切换会话：停在最新消息
    sid2 = "sess_scroll_test"
    s2 = cp.ChatSession(session_id=sid2, title="第二个会话")
    s2.messages.append(ChatMessage(role="user", content="另一会话\n" * 80))
    s2.messages.append(ChatMessage(role="assistant", content="另一回答\n" * 160))
    page.sessions[sid2] = s2
    page.session_list.addItem("第二个会话")
    page._request_in_flight = False
    page._on_session_selected(page.session_list.count() - 1)
    pump(app)
    results["session_switch_at_bottom"] = bar.value() >= bar.maximum() - 4
    results["session_switch_stick"] = page._chat_stick_bottom

    # 5) 从别的模块回到对话页：重新显示后停在最新
    bar.setValue(0)
    pump(app)
    page.hide()
    pump(app, 2)
    page.show()
    pump(app)
    results["reshow_at_bottom"] = bar.value() >= bar.maximum() - 4

    ok = all(bool(results[k]) for k in (
        "at_bottom_initial", "follow_after_token", "still_not_stick",
        "user_scroll_up_preserved", "stick_after_back_to_bottom", "follow_again",
        "session_switch_at_bottom", "session_switch_stick", "reshow_at_bottom",
    ))
    print("scroll smoke:", "PASS" if ok else "FAIL")
    for key, value in results.items():
        print(f"  {key}: {value}")
    try:
        page.close()
    except Exception:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
