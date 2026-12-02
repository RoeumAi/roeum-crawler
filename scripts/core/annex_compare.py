"""신구 대비용 별표 본문 비교. 표 복원 모듈의 글자 서명 도구를 쓰되, 비교 규칙은 복원과 따로 둔다."""
from scripts.core.annex_box_table import _comparable, _signature, _without_repeated_headers


def same_annex_text(old: str, new: str, *, one_side_restored: bool) -> bool:
    """두 판본의 별표 본문이 서식만 다른가(신구 대비의 '변경 없음' 판정).

    기본은 글자 서명을 순서대로 견준다. one_side_restored(한쪽만 선 그림으로 되살린 표)일 때는 글자와 그 수만
    견준다 — 깨진 PDF 표는 여러 칸의 글이 줄마다 섞여 순서가 다르고, 쪽마다 표 머리가 되풀이된다
    (2026-12-01 운영 복원 후보 53건: 순서까지 같은 것 7건, 글자와 수가 같은 것 52건. 나머지 1건은 PDF 표에
    '지정 취소' 4자가 빠져 있었다). 숫자 단위 대조는 함께 걸지 않는다 — PDF 가 '500' 을 두 줄로 나눈 별표가
    '개정'이 된다. 한계: 서식이 다른 두 판본 사이에서 글자 위치만 바뀐 개정(두 금액을 맞바꿈)은 알 수 없다.
    """
    if _signature(old) == _signature(new):
        return True
    return one_side_restored and (_comparable(_without_repeated_headers(old))
                                  == _comparable(_without_repeated_headers(new)))
