"""
변경 감지 및 버전 관리 유틸리티

기능:
- 문서 내용 변경 감지
- 스키마 검증
- 버전 업데이트 결정
- 변경사항 로깅
"""

import hashlib
from typing import Dict, List, Optional
from datetime import datetime

from scripts.core.annex_compare import same_annex_text
from scripts.core.annex_units import UNLISTED_ANNEX_PREFIXES
from scripts.core.law_subtitle import strip_subtitle_noise


def _compared(doc: Dict, field: str, subtitle_noise: bool = False) -> str:
    """비교에 쓸 필드 값. `subtitle_noise`(법령 컬렉션만)면 부제는 끝의 수집 잡음을 뗀 값으로 견줘,
    저장된 판본의 잡음 유무와 상관없이 새 버전이 생기지 않게 한다. 다른 컬렉션의 부제는 그대로 견준다."""
    value = doc.get(field, '')
    return strip_subtitle_noise(value) if subtitle_noise and field == 'sub_title' else value


class ChangeDetector:
    """문서 변경 감지 및 버전 관리"""
    
    @staticmethod
    def calculate_content_hash(content: str) -> str:
        """
        문서 내용의 SHA256 해시 계산
        
        Args:
            content: 문서 내용 (title + sub_title + content)
        
        Returns:
            SHA256 해시값 (16진수 문자열)
        """
        if not content:
            return ""
        
        content_str = content.strip()
        return hashlib.sha256(content_str.encode('utf-8')).hexdigest()
    
    @staticmethod
    def is_content_changed(old_doc: Dict, new_doc: Dict, subtitle_noise: bool = False) -> bool:
        """
        문서 내용이 변경되었는지 판단
        
        Args:
            old_doc: 기존 MongoDB 문서
            new_doc: 새로운 문서
        
        Returns:
            True: 내용이 변경됨 (새 버전 필요)
            False: 내용이 동일함 (업데이트만 수행)
        """
        if not old_doc:
            return True  # 기존 문서 없으면 새 버전
        
        # 비교할 필드
        compare_fields = ['title', 'sub_title', 'content']
        
        for field in compare_fields:
            old_value = _compared(old_doc, field, subtitle_noise).strip()
            new_value = _compared(new_doc, field, subtitle_noise).strip()
            
            if old_value != new_value:
                return True  # 하나라도 다르면 변경됨
        
        return False  # 모두 동일하면 변경 없음
    
    @staticmethod
    def compare_documents(old_doc: Dict, new_doc: Dict, subtitle_noise: bool = False) -> Dict:
        """
        두 문서를 상세 비교
        
        Args:
            old_doc: 기존 문서
            new_doc: 새로운 문서
        
        Returns:
            {
                "changed": bool,
                "changed_fields": [field names],
                "old_hash": old content hash,
                "new_hash": new content hash,
                "changes": {field: {"old": value, "new": value}}
            }
        """
        comparison = {
            "changed": False,
            "changed_fields": [],
            "changes": {}
        }
        
        # 해시 계산
        old_content = f"{old_doc.get('title', '')}{_compared(old_doc, 'sub_title', subtitle_noise)}{old_doc.get('content', '')}"
        new_content = f"{new_doc.get('title', '')}{_compared(new_doc, 'sub_title', subtitle_noise)}{new_doc.get('content', '')}"
        
        comparison["old_hash"] = ChangeDetector.calculate_content_hash(old_content)
        comparison["new_hash"] = ChangeDetector.calculate_content_hash(new_content)
        
        # 필드별 비교
        compare_fields = ['title', 'sub_title', 'content']
        
        for field in compare_fields:
            old_value = _compared(old_doc, field, subtitle_noise)
            new_value = _compared(new_doc, field, subtitle_noise)
            
            if old_value != new_value:
                comparison["changed"] = True
                comparison["changed_fields"].append(field)
                comparison["changes"][field] = {
                    "old": old_value[:100] if len(str(old_value)) > 100 else old_value,
                    "new": new_value[:100] if len(str(new_value)) > 100 else new_value
                }
        
        return comparison
    
    @staticmethod
    def needs_new_version(old_doc: Optional[Dict], new_doc: Dict, 
                         effective_date_changed: bool = False, subtitle_noise: bool = False) -> bool:
        """
        새 버전이 필요한지 판단
        
        Args:
            old_doc: 기존 활성 문서 (None이면 신규)
            new_doc: 새로운 문서
            effective_date_changed: 효력일자가 변경되었는지 여부
        
        Returns:
            True: 새 버전 필요 (기존 버전 비활성화)
            False: 기존 버전 유지 (메타데이터만 업데이트)
        """
        # 기존 문서 없으면 새 버전
        if not old_doc:
            return True
        
        # 효력일자 변경되면 새 버전
        if effective_date_changed:
            return True
        
        # 내용 변경되면 새 버전
        if ChangeDetector.is_content_changed(old_doc, new_doc, subtitle_noise):
            return True
        
        # 모두 동일하면 기존 버전 유지
        return False


class VersionManager:
    """버전 관리 및 메타데이터 업데이트"""

    @staticmethod
    def version_of(doc: Optional[Dict]) -> int:
        """문서의 현재 버전 번호. 예전에 `current_version` 키로만 저장된 문서도 읽는다."""
        metadata = (doc or {}).get("metadata", {})
        return int(metadata.get("version") or metadata.get("current_version") or 1)
    
    @staticmethod
    def prepare_version_update(current_doc: Dict, new_doc: Dict, 
                              comparison: Dict) -> Dict:
        """
        버전 업데이트를 위한 메타데이터 준비
        
        Args:
            current_doc: 현재 활성 문서
            new_doc: 새로운 문서
            comparison: 변경 비교 결과
        
        Returns:
            업데이트된 메타데이터
        """
        metadata = new_doc.get("metadata", {})
        
        # 버전 정보 추가. 읽는 쪽은 `version` 이므로 둘 다 같은 값으로 쓴다(예전에는 current_version 만 써서 2에서 멈췄다).
        new_version = VersionManager.version_of(current_doc) + 1 if current_doc else 1
        version_info = {
            "version": new_version,
            "current_version": new_version,
            "previous_version_id": current_doc.get("_id") if current_doc else None,
            "change_summary": {
                "fields_changed": comparison.get("changed_fields", []),
                "content_hash_changed": comparison.get("old_hash") != comparison.get("new_hash")
            },
            "updated_at": datetime.now().isoformat()
        }
        
        # 메타데이터에 버전 정보 추가
        metadata.update(version_info)

        # created_at이 비어 있으면(스크래퍼가 누락) 삽입 시점으로 채운다.
        # 비어 있으면 refresh 재계산의 created_at tie-break에서 항상 지게 된다.
        if not metadata.get("created_at"):
            metadata["created_at"] = datetime.now().strftime('%Y-%m-%d')

        return metadata
    
    @staticmethod
    def prepare_metadata_update(current_doc: Dict, new_doc: Dict) -> Dict:
        """
        메타데이터만 업데이트할 때 준비
        
        Args:
            current_doc: 현재 활성 문서
            new_doc: 새로운 문서
        
        Returns:
            업데이트할 메타데이터
        """
        metadata = new_doc.get("metadata", {})
        
        # 기존 버전 정보 유지
        if current_doc:
            metadata["version"] = VersionManager.version_of(current_doc)
            # 기존 created_at이 None이면(과거 버그 데이터) 새 문서 값으로 백필
            metadata["created_at"] = (
                current_doc.get("metadata", {}).get("created_at")
                or metadata.get("created_at")
                or datetime.now().strftime('%Y-%m-%d')
            )
            # 내용 변경 없을 때는 updated_at도 유지
            metadata["updated_at"] = current_doc.get("metadata", {}).get("updated_at")
        
        # 마지막 체크 시간만 갱신
        metadata["last_check_at"] = datetime.now().isoformat()
        
        return metadata


class ChangeLogger:
    """변경사항 로깅"""
    
    @staticmethod
    def log_change_detection(doc_id: str, comparison: Dict, logger) -> None:
        """변경 감지 결과 로깅"""
        if comparison["changed"]:
            logger.info(f"📝 문서 변경 감지: {doc_id}")
            for field in comparison["changed_fields"]:
                logger.info(f"   - {field}: 변경됨")
                if field in comparison["changes"]:
                    old_val = comparison["changes"][field]["old"]
                    new_val = comparison["changes"][field]["new"]
                    logger.debug(f"     OLD: {old_val}")
                    logger.debug(f"     NEW: {new_val}")
        else:
            logger.info(f"✅ 문서 내용 동일: {doc_id} (메타데이터만 업데이트)")
    
    @staticmethod
    def log_version_action(doc_id: str, action: str, details: Dict, logger) -> None:
        """버전 관리 액션 로깅"""
        if action == "new_version":
            logger.info(f"🆕 새 버전 생성: {doc_id}")
            logger.info(f"   - 이유: {details.get('reason', 'unknown')}")
            logger.info(f"   - 버전: {details.get('version_number', 'unknown')}")
            if details.get('previous_version_id'):
                logger.debug(f"   - 이전 버전 ID: {details['previous_version_id']}")
        
        elif action == "update_existing":
            logger.info(f"🔄 기존 버전 업데이트: {doc_id}")
            logger.info(f"   - 버전: {details.get('version_number', 'unknown')} (변경 없음)")
            logger.info(f"   - 메타데이터 업데이트: {', '.join(details.get('updated_fields', []))}")


def _is_restored(row: Dict) -> bool:
    """표를 법령 API 선 그림으로 되살린 별표 행인가."""
    return bool(((row.get("metadata") or {}).get("extraction_quality") or {}).get("table_source"))


class ArticleDiffBuilder:
    """old/new 조문 리스트를 article_number 기준으로 매칭해 신구대조표를 만든다."""

    @staticmethod
    def build(old_articles: List[Dict], new_articles: List[Dict]) -> List[Dict]:
        """
        old_articles/new_articles: [{"article_number": str, "content": str}, ...]
        별표(번호가 '별표'로 시작)는 저장 글이 달라도 표 서식만 다르면 무변경이다(same_annex_text). 두 판본 중
        한쪽만 표를 되살렸는지는 metadata.extraction_quality.table_source 로 안다.

        Returns:
            무변경 조문을 제외한 diff 리스트:
            [{"article_number": str, "change_type": "개정"|"신설"|"삭제",
              "old_content": str|None, "new_content": str|None}]
        """
        old_rows = {a["article_number"]: a for a in old_articles if a.get("article_number")}
        new_rows = {a["article_number"]: a for a in new_articles if a.get("article_number")}
        # 자료 별지·붙임·별첨은 두 판본 모두에 그 종류의 행이 있을 때만 비교한다. 한쪽이 비면(저장하기 전 판본,
        # 저장 실패) '신설'·'삭제'로 잘못 보이지 않게 양쪽에서 뺀다.
        for prefix in UNLISTED_ANNEX_PREFIXES:
            if not all(any(str(n).startswith(prefix) for n in rows) for rows in (old_rows, new_rows)):
                old_rows, new_rows = ({n: row for n, row in rows.items() if not str(n).startswith(prefix)}
                                      for rows in (old_rows, new_rows))

        diffs = []
        for article_number in set(old_rows) | set(new_rows):
            old_row, new_row = old_rows.get(article_number), new_rows.get(article_number)
            old_content = None if old_row is None else old_row.get("content", "")
            new_content = None if new_row is None else new_row.get("content", "")

            if old_content is not None and new_content is not None:
                if old_content == new_content:
                    continue
                if str(article_number).startswith("별표") and same_annex_text(
                        old_content, new_content, one_side_restored=_is_restored(old_row) != _is_restored(new_row)):
                    continue
                if ArticleDiffBuilder._is_deleted_marker(new_content):
                    diffs.append({
                        "article_number": article_number,
                        "change_type": "삭제",
                        "old_content": old_content,
                        "new_content": None,
                    })
                else:
                    diffs.append({
                        "article_number": article_number,
                        "change_type": "개정",
                        "old_content": old_content,
                        "new_content": new_content,
                    })
            elif old_content is None and new_content is not None:
                diffs.append({
                    "article_number": article_number,
                    "change_type": "신설",
                    "old_content": None,
                    "new_content": new_content,
                })
            elif old_content is not None and new_content is None:
                diffs.append({
                    "article_number": article_number,
                    "change_type": "삭제",
                    "old_content": old_content,
                    "new_content": None,
                })
        return diffs

    @staticmethod
    def _is_deleted_marker(content: str) -> bool:
        normalized = (content or "").strip().strip("<>").strip()
        return normalized == "삭제"
