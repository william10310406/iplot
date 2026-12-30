"""iPLoT.bat 能在繁中 Windows（字碼頁 950）雙擊執行的三個前提，只寫在 bat 的註解裡；這裡用位元組守著。

cmd 用主控台的字碼頁一邊讀一邊執行 bat：有 BOM、有單獨的 LF、或 `:main` 之前出現非 ASCII，
950 的新視窗就會讀錯位置、把中文行切開當指令跑。CI 的 Windows runner 不是 950，抓不到這件事。
`.gitattributes` 的 `*.bat text eol=crlf` 讓每個系統 checkout 出來都是 CRLF，所以這些檢查在 Linux、macOS 上也成立。
"""

from pathlib import Path

BAT = Path(__file__).resolve().parent.parent / "iPLoT.bat"


def _bytes() -> bytes:
    return BAT.read_bytes()


def test_bat_has_no_bom():
    assert not _bytes().startswith(b"\xef\xbb\xbf")


def test_bat_is_crlf_only():
    data = _bytes()
    assert data.count(b"\n") == data.count(b"\r\n"), "iPLoT.bat 裡有單獨的 LF（要全部是 CRLF）"
    assert data.endswith(b"\r\n")


def test_bat_is_ascii_before_main_and_utf8_after():
    data = _bytes()
    marker = b"\r\n:main\r\n"
    assert data.count(marker) == 1, "iPLoT.bat 要剛好有一個 :main 標籤"
    head = data[: data.index(marker)]
    head.decode("ascii")  # :main 之前要能用任何字碼頁讀對
    data.decode("utf-8")  # :main 之後以 UTF-8（chcp 65001）讀
