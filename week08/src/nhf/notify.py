# 데스크톱 알림. watch 가 조건부 주문을 보내거나 거부하면 사람이 터미널을 보고 있지 않아도 알 수 있게 한다
# Windows: 추가 패키지 없이 Windows PowerShell 5.1 의 WinRT 알림 API (토스트)
# Mac: osascript 의 display notification (12/10 추가). 제목과 본문은 스크립트 글자에 넣지 않고 인자(argv)로 넘긴다
# 둘 다 별도 프로세스로 띄우고 기다리지 않는다 (주문 경로를 늦추지 않음)
# 다른 OS 이거나 실패하면 조용히 넘어간다: 알림은 기록(journal)을 대신하지 않는다
import base64
import subprocess
import sys
from xml.sax.saxutils import escape

APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"  # 등록된 앱 ID 가 있어야 알림이 뜬다
SCRIPT = """$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('{xml}')
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app}').Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def script(title, body):
    """알림을 띄우는 PowerShell 스크립트. 제목, 본문은 XML 이스케이프 후 작은따옴표를 두 번 써서 문자열 밖으로 못 나가게 한다"""
    xml = (f"<toast><visual><binding template=\"ToastGeneric\"><text>{escape(title)}</text>"
           f"<text>{escape(body)}</text></binding></visual></toast>")
    return SCRIPT.format(xml=xml.replace("'", "''"), app=APP_ID)


# Mac: 알림 문구를 인자로 받는 AppleScript. 따옴표나 백슬래시가 섞여도 스크립트가 깨지지 않는다
MAC_SCRIPT = ["-e", "on run argv", "-e", 'display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"',
              "-e", "end run"]


def mac_args(title, body):
    return ["osascript", *MAC_SCRIPT, str(title), str(body)]


def notify(title, body):
    if sys.platform == "darwin":
        try:
            subprocess.Popen(mac_args(title, body), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
    if sys.platform != "win32":
        return False
    enc = base64.b64encode(script(title, body).encode("utf-16-le")).decode()
    try:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)  # 창 없이
        return True
    except OSError:
        return False


def selfcheck():
    s = script("제목 <a>", "본문 'x' & y")
    assert "&lt;a&gt;" in s and "''x''" in s and "&amp;" in s  # 꺾쇠, 따옴표, & 가 스크립트를 깨지 않는다
    a = mac_args('제목 "x"', "본문\\ y")
    assert a[-2:] == ['제목 "x"', "본문\\ y"] and all('"x"' not in x for x in a[:-2])  # 문구는 스크립트 밖 인자로만
    return "notify selfcheck 통과"
