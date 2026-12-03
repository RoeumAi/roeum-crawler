"""별표 본문(PDF 추출 결과)의 HTML 줄바꿈 흔적을 걷어 내는 순수 함수(멱등).

추출 서버는 표 칸 안의 줄바꿈을 ` <br> ` 로 적는다. 표는 `metadata.document_blocks` 로 따로 보존되므로 본문 글에서는
표 칸 안 `<br>` 을 공백 하나로, 표 밖 줄의 `<br>` 을 줄바꿈으로 바꾼다. 글자·숫자는 하나도 지우지 않는다
(공백·줄바꿈만 바뀌어 신구 대비의 글자 서명과 같다).

수식이 깨진 사용자 정의 영역 문자(U+E000~F8FF)는 원본 PDF 에서 글꼴이 글자를 주지 않은 것이라 여기서 고치지 않는다.
없애거나 가리지 않고 세어 보고만 한다(`private_use_count`). 같은 코드가 글꼴 부분집합마다 다른 글자라 대응표를 만들 수
없어, 고치는 일은 `manual.py fix:annex-reextract`(이미지 인식으로 다시 추출)가 맡는다.
"""
import re

_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_CELL_BR = re.compile(r"[ \t]*<br\s*/?>[ \t]*", re.IGNORECASE)
_PRIVATE_USE = re.compile("[-]")


def clean_annex_text(text: str) -> str:
    if not text or not _BR.search(text):
        return text
    lines = []
    for line in text.split("\n"):
        if line.lstrip(" \t").startswith("|"):
            line = _CELL_BR.sub(" ", line)
        else:
            line = _BR.sub("\n", line)
        lines.append(line)
    return "\n".join(lines)


def private_use_count(text: str) -> int:
    return len(_PRIVATE_USE.findall(text or ""))
