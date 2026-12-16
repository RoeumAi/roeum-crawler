"""제목·부제에 해제되지 않은 채 남는 HTML 엔티티(`&#8231;` 등)를 푸는 순수 함수(멱등).

노동위(nlrc.go.kr) 화면은 글자를 한 번 더 감싸 `&amp;#8231;` 로 내려줄 때가 있어, 파서가 한 번 풀어도 `&#8231;` 가 남는다.
엔티티가 없는 글은 그대로 돌려준다(풀린 no-break space 는 보통 공백으로). 본문(content)에는 쓰지 않는다 — 본문이 바뀌면 content_hash·임베딩이 달라진다.
"""
from __future__ import annotations

import html
import re

ENTITY_PATTERN = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")
_MAX_ROUNDS = 3  # 이중·삼중 감쌈까지만 푼다(끝없이 돌지 않게)


def decode_entities(text) -> str:
    value = "" if text is None else str(text)
    for _ in range(_MAX_ROUNDS):
        if not ENTITY_PATTERN.search(value):
            break
        decoded = html.unescape(value)
        if decoded == value:
            break
        value = decoded
    # `&nbsp;` 는 보통 공백으로 — 수집기 clean_text(공백 합치기)가 같은 글을 보통 공백으로 만들어 바이트가 갈리지 않게
    return value.replace("\xa0", " ")
