"""산재 3종 초기 적재·수동 실행. 기본은 미리 보기(DB 읽기만)이고 --yes 를 줘야 쓴다.

    python3 manual.py datagokr:sync                               # 4단계 미리 보기
    python3 manual.py datagokr:sync --dataset review --yes        # 심사결정서 저장
    python3 manual.py datagokr:sync --dataset moleg --limit 1500 --yes

순서: review → moleg(법제처 산재판례) → rulings(data.go.kr 보충) → disease. rulings 는 moleg 가 끝나야 저장한다.
"""
import argparse
import json
import sys

from dotenv import load_dotenv

DATASETS = ("review", "moleg", "rulings", "disease")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", choices=(*DATASETS, "all"), default="all")
    parser.add_argument("--yes", action="store_true", help="저장한다(없으면 미리 보기)")
    parser.add_argument("--limit", type=int, help="이번에 저장할 문서 수 상한")
    parser.add_argument("--include-short", action="store_true", help="정형 기각문·900자 미만 판결도 받는다(숨김 표시)")
    parser.add_argument("--force", action="store_true", help="moleg 가 남아 있어도 rulings 를 저장한다")
    args = parser.parse_args(argv)
    if args.yes and args.dataset == "all":
        parser.error("저장은 --dataset 하나씩 한다")
    return args


def run(db, args, config) -> list[dict]:
    from scripts.datagokr import moleg, sync
    results = []
    for dataset in DATASETS if args.dataset == "all" else (args.dataset,):
        if dataset != "moleg" and not getattr(config, dataset):
            results.append({"dataset": dataset, "disabled": True})
            continue
        try:
            if dataset == "moleg":
                results.append(moleg.sync_moleg(db, config, apply=args.yes, limit=args.limit,
                                                include_short=args.include_short or None))
            elif dataset == "rulings":
                if args.yes and not args.force:
                    left = len(moleg.list_missing(db, include_short=args.include_short or config.include_short)[0])
                    if left:
                        raise sync.SyncFailed(f"법제처 산재판례 {left}건이 아직 없습니다(--dataset moleg 먼저)")
                results.append(sync.sync_rulings(db, config, apply=args.yes, limit=args.limit,
                                                 include_short=args.include_short or None))
            else:
                results.append(sync.sync_simple(db, dataset, config, apply=args.yes, limit=args.limit))
        except Exception as exc:  # noqa: BLE001 - 한 자료의 실패가 다음 미리 보기를 막지 않는다
            results.append({"dataset": dataset, "failed": 1, "error": f"{type(exc).__name__}: {exc}"[:300]})
    return results


def main(argv=None) -> int:
    args = parse_args(argv)
    load_dotenv()
    from scripts.core.config import load_datagokr_config
    from scripts.core.database.mongo_client import get_mongo_db
    results = run(get_mongo_db(), args, load_datagokr_config())
    print("저장 결과" if args.yes else "미리 보기(저장하지 않음)")
    for result in results:
        print(json.dumps(result, ensure_ascii=False))
    return 1 if any(r.get("failed") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
