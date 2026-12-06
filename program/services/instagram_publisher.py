"""Instagram Platform API 캐러셀(4~6컷 다중 이미지) 일괄 업로드 모듈."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests


def _safe_json(resp) -> dict[str, Any]:
    try:
        return resp.json()
    except Exception:
        return {"error": {"message": resp.text[:300]}}


def explain_meta_error(data: dict[str, Any]) -> str:
    """Meta(인스타) API 오류를 알아보기 쉬운 안내로 바꾼다."""
    err = (data or {}).get("error") or {}
    code = err.get("code")
    sub = err.get("error_subcode")
    msg = err.get("message", "") or str(data)[:300]
    if code == 190:
        if "parse" in msg.lower():
            hint = "토큰 형식이 이 API 주소와 맞지 않거나 잘못 복사됐어요. '인스타 연결 확인'을 눌러 보세요."
        else:
            hint = "토큰이 만료됐거나 취소됐어요. Meta 개발자 대시보드에서 토큰을 새로 받아 .env에 넣어 주세요."
    elif code in (10, 200) or (isinstance(code, int) and 200 <= code < 300):
        hint = "토큰에 게시 권한(instagram_content_publish 또는 instagram_business_content_publish)이 없어요."
    elif code in (4, 9) or sub in BLOCK_SUBCODES:
        hint = (
            "인스타가 게시를 잠시 막았어요. 짧은 시간에 여러 개를 올리면 생기는 스팸 방지 제한이에요. "
            "몇 시간~하루 쉬었다가 1개만 올려 보세요. 계속 다시 시도하면 더 오래 막힐 수 있어요."
        )
    elif code in (17, 32, 613):
        hint = "요청이 너무 많아 잠시 막혔어요. 몇 분 뒤 다시 시도해 주세요."
    elif code == 100 and "image" in msg.lower() or sub in (2207052, 2207026, 2207004):
        hint = "인스타가 이미지 주소를 못 가져왔어요. GitHub 저장소가 Public인지 확인해 주세요."
    elif code == 100:
        hint = "요청 값이 잘못됐어요. IG_USER_ID가 숫자 계정 ID인지 확인해 주세요."
    else:
        hint = ""
    code_text = f"{code}/{sub}" if sub else f"{code}"
    return f"{hint} (Meta 오류 {code_text}: {msg})".strip()


BLOCK_CODES = (4, 9, 17, 32, 613)
BLOCK_SUBCODES = (2207051, 2207042)


class PublishBlocked(RuntimeError):
    """인스타가 게시를 막은 상태(요청 한도·스팸 방지). 이어서 더 올리면 더 오래 막힐 수 있다."""


def is_block_error(data: dict[str, Any]) -> bool:
    err = (data or {}).get("error") or {}
    return err.get("code") in BLOCK_CODES or err.get("error_subcode") in BLOCK_SUBCODES


class InstagramPublisher:
    """Instagram API(Instagram Login / Unified Login / Graph API) 캐러셀 발행기."""

    def __init__(
        self,
        ig_user_id: str | None = None,
        access_token: str | None = None,
        api_base: str | None = None,
    ) -> None:
        self.ig_user_id = (ig_user_id or os.getenv("IG_USER_ID", "")).strip()
        self.access_token = (access_token or os.getenv("IG_ACCESS_TOKEN", "")).strip()
        self.api_base = (
            api_base or os.getenv("IG_API_BASE", "https://graph.instagram.com/v22.0")
        ).rstrip("/")

    # ── 토큰 종류에 맞게 API 주소·계정 ID를 자동으로 맞춘다 ──────────────────────
    # · Instagram 로그인 토큰(IG로 시작)  → graph.instagram.com, 계정 ID는 /me 로 확인
    # · Facebook 로그인 토큰(EAA로 시작) → graph.facebook.com, 계정 ID는 연결된 페이지의
    #   instagram_business_account 로 확인 (IG_USER_ID에 인스타 아이디를 적어도 찾아 줌)
    _resolved = False
    username = ""

    @property
    def token_type(self) -> str:
        if self.access_token.startswith("EAA"):
            return "facebook"
        if self.access_token.startswith("IG"):
            return "instagram"
        return "unknown"

    def _validate_credentials(self) -> None:
        if not self.access_token or "여기에_" in self.access_token:
            raise ValueError("IG_ACCESS_TOKEN이 설정되지 않았습니다 (.env 파일을 확인하세요).")
        if self._resolved:
            return
        token_type = self.token_type
        if token_type == "facebook" and "graph.instagram.com" in self.api_base:
            self.api_base = self.api_base.replace("graph.instagram.com", "graph.facebook.com")
        elif token_type == "instagram" and "graph.facebook.com" in self.api_base:
            self.api_base = self.api_base.replace("graph.facebook.com", "graph.instagram.com")

        uid = self.ig_user_id if "여기에_" not in self.ig_user_id else ""
        if token_type == "facebook":
            self.ig_user_id, self.username = self._find_business_account(uid)
        elif not uid.isdigit():
            self.ig_user_id, self.username = self._me_account()
        self._resolved = True

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        resp = requests.get(
            f"{self.api_base}/{path}", params={**params, "access_token": self.access_token}, timeout=20
        )
        data = resp.json() if resp.content else {}
        if not resp.ok or "error" in data:
            raise RuntimeError(explain_meta_error(data))
        return data

    def _me_account(self) -> tuple[str, str]:
        data = self._get("me", {"fields": "user_id,username"})
        return str(data.get("user_id") or data.get("id") or ""), data.get("username", "")

    def _find_business_account(self, hint: str) -> tuple[str, str]:
        """Facebook 토큰: 내가 관리하는 페이지에 연결된 인스타 비즈니스 계정을 찾는다."""
        if hint.isdigit():
            return hint, ""
        found: list[tuple[str, str]] = []
        errors: list[RuntimeError] = []
        # 1) 사용자 토큰: 내가 관리하는 페이지 목록에서 찾는다
        try:
            data = self._get("me/accounts", {"fields": "name,instagram_business_account{id,username}"})
            found = [
                (p["instagram_business_account"]["id"], p["instagram_business_account"].get("username", ""))
                for p in data.get("data", [])
                if p.get("instagram_business_account")
            ]
        except RuntimeError as exc:
            errors.append(exc)
        # 2) 페이지 토큰(만료 없는 토큰): /me 가 페이지 자신이다
        if not found:
            try:
                acc = self._get("me", {"fields": "instagram_business_account{id,username}"}).get(
                    "instagram_business_account"
                )
                if acc:
                    found = [(acc["id"], acc.get("username", ""))]
            except RuntimeError as exc:
                errors.append(exc)
        if not found and len(errors) == 2:
            raise errors[0]
        if not found:
            raise RuntimeError(
                "이 Facebook 토큰으로는 연결된 인스타 비즈니스 계정을 찾지 못했어요. "
                "인스타 계정이 Facebook 페이지에 연결돼 있는지, 토큰 권한에 instagram_basic·instagram_content_publish·"
                "pages_show_list·pages_read_engagement가 있는지 확인하세요. "
                "더 간단한 방법은 Meta 앱의 'Instagram 로그인' 방식으로 IG로 시작하는 토큰을 새로 받는 거예요."
            )
        wanted = hint.lstrip("@").lower()
        for acc_id, uname in found:
            if wanted and uname.lower() == wanted:
                return acc_id, uname
        if len(found) == 1:
            return found[0]
        names = ", ".join(u for _, u in found)
        raise RuntimeError(f"연결된 인스타 계정이 여러 개예요({names}). .env의 IG_USER_ID에 올릴 계정 아이디를 적어 주세요.")

    def check_connection(self) -> dict[str, Any]:
        """토큰 종류·API 주소·인스타 계정을 확인한다 (스튜디오의 '인스타 연결 확인' 버튼)."""
        self._validate_credentials()
        if not self.username:
            try:
                fields = "username" if self.token_type == "facebook" else "user_id,username"
                self.username = self._get(self.ig_user_id, {"fields": fields}).get("username", "")
            except Exception:
                pass
        return {
            "ok": True,
            "token_type": {"facebook": "Facebook 로그인 토큰(EAA…)", "instagram": "Instagram 로그인 토큰(IG…)"}.get(
                self.token_type, "알 수 없는 형식"
            ),
            "api_base": self.api_base,
            "ig_user_id": self.ig_user_id,
            "username": self.username,
        }

    def check_publishing_limit(self) -> dict[str, Any]:
        """24시간 내 현재 API 게시 횟수 한도를 조회한다."""
        self._validate_credentials()
        url = f"{self.api_base}/{self.ig_user_id}/content_publishing_limit"
        resp = requests.get(
            url,
            params={
                "fields": "quota_usage,config",
                "access_token": self.access_token,
            },
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()

    def _create_item_container(self, image_url: str, alt_text: str = "") -> str:
        """1단계: 캐러셀에 들어갈 개별 이미지 컨테이너를 생성한다."""
        url = f"{self.api_base}/{self.ig_user_id}/media"
        payload: dict[str, Any] = {
            "image_url": image_url,
            "is_carousel_item": "true",
            "access_token": self.access_token,
        }
        if alt_text:
            payload["alt_text"] = alt_text[:1000]

        resp = requests.post(url, data=payload, timeout=30)
        if not resp.ok:
            raise RuntimeError(f"개별 이미지 컨테이너 생성 실패: {explain_meta_error(_safe_json(resp))}")
        return resp.json()["id"]

    def _wait_for_container_ready(self, container_id: str, timeout_sec: int = 45) -> None:
        """컨테이너 처리 상태(FINISHED)를 확인한다."""
        url = f"{self.api_base}/{container_id}"
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            resp = requests.get(
                url,
                params={
                    "fields": "status_code",
                    "access_token": self.access_token,
                },
                timeout=15,
            )
            if resp.ok:
                status = resp.json().get("status_code")
                if status in ("FINISHED", None):
                    return
                if status == "ERROR":
                    raise RuntimeError(f"미디어 컨테이너 처리 오류(id={container_id})")
            time.sleep(2)

    def publish_carousel(
        self,
        image_urls: list[str],
        caption: str,
        alt_texts: list[str] | None = None,
    ) -> dict[str, Any]:
        """2~20장의 공개 이미지 URL을 하나의 인스타그램 캐러셀 게시물로 발행한다."""
        self._validate_credentials()
        if not (2 <= len(image_urls) <= 20):
            raise ValueError("캐러셀 게시물은 최소 2장, 최대 20장의 이미지가 필요합니다.")

        # 1단계: 개별 이미지 컨테이너 생성
        child_ids: list[str] = []
        for idx, img_url in enumerate(image_urls):
            alt = alt_texts[idx] if alt_texts and idx < len(alt_texts) else ""
            cid = self._create_item_container(img_url, alt_text=alt)
            child_ids.append(cid)

        # 2단계: 캐러셀 묶음 컨테이너 생성
        carousel_resp = requests.post(
            f"{self.api_base}/{self.ig_user_id}/media",
            data={
                "media_type": "CAROUSEL",
                "children": ",".join(child_ids),
                "caption": caption,
                "access_token": self.access_token,
            },
            timeout=30,
        )
        if not carousel_resp.ok:
            raise RuntimeError(f"캐러셀 컨테이너 생성 실패: {explain_meta_error(_safe_json(carousel_resp))}")
        carousel_id = carousel_resp.json()["id"]

        self._wait_for_container_ready(carousel_id)

        # 3단계: 최종 발행 (media_publish)
        publish_resp = requests.post(
            f"{self.api_base}/{self.ig_user_id}/media_publish",
            data={
                "creation_id": carousel_id,
                "access_token": self.access_token,
            },
            timeout=30,
        )
        if not publish_resp.ok:
            data = _safe_json(publish_resp)
            # 인스타는 가끔 실제로는 올려 놓고 오류를 돌려준다 → 다시 올리면 중복 게시가 된다
            media_id = self.find_recent_post(caption)
            if media_id:
                return {
                    "published_media_id": media_id,
                    "carousel_container_id": carousel_id,
                    "child_container_ids": child_ids,
                    "image_count": len(image_urls),
                    "note": "오류 응답이 왔지만 실제로는 올라가 있었어요",
                }
            message = f"인스타그램 최종 발행 실패: {explain_meta_error(data)}"
            if is_block_error(data):
                raise PublishBlocked(message)
            raise RuntimeError(message)

        result = publish_resp.json()
        return {
            "published_media_id": result.get("id"),
            "carousel_container_id": carousel_id,
            "child_container_ids": child_ids,
            "image_count": len(image_urls),
        }


    def _wait_for_video_ready(self, container_id: str, timeout_sec: int = 300) -> None:
        """릴스 영상 컨테이너는 처리에 시간이 걸린다. FINISHED가 될 때까지 기다린다."""
        url = f"{self.api_base}/{container_id}"
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            resp = requests.get(
                url,
                params={"fields": "status_code,status", "access_token": self.access_token},
                timeout=20,
            )
            if resp.ok:
                data = resp.json()
                status = data.get("status_code")
                if status in ("FINISHED", None):
                    return
                if status in ("ERROR", "EXPIRED"):
                    raise RuntimeError(
                        f"영상 처리 실패(id={container_id}): {data.get('status') or status}. "
                        "MP4 규격(9:16·H.264·AAC·90초 이내)과 공개 주소를 확인하세요."
                    )
            time.sleep(5)
        raise RuntimeError(
            f"영상 처리가 {timeout_sec}초 안에 끝나지 않았습니다(id={container_id}). "
            "인스타가 영상 주소를 못 가져왔을 수 있으니 잠시 뒤 다시 시도하세요."
        )

    def publish_reels(
        self,
        video_url: str,
        caption: str,
        cover_url: str = "",
        share_to_feed: bool = True,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        """공개 MP4 주소 하나를 인스타그램 릴스(REELS)로 발행한다."""
        self._validate_credentials()
        if not str(video_url).startswith("https://"):
            raise ValueError("릴스 영상은 https로 열리는 공개 주소여야 합니다 (GitHub raw 주소).")

        payload: dict[str, Any] = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": self.access_token,
        }
        if cover_url and str(cover_url).startswith("https://"):
            payload["cover_url"] = cover_url

        resp = requests.post(f"{self.api_base}/{self.ig_user_id}/media", data=payload, timeout=60)
        if not resp.ok:
            data = _safe_json(resp)
            message = f"릴스 컨테이너 생성 실패: {explain_meta_error(data)}"
            if is_block_error(data):
                raise PublishBlocked(message)
            raise RuntimeError(message)
        container_id = str(resp.json()["id"])

        self._wait_for_video_ready(container_id, timeout_sec=timeout_sec)

        publish_resp = requests.post(
            f"{self.api_base}/{self.ig_user_id}/media_publish",
            data={"creation_id": container_id, "access_token": self.access_token},
            timeout=60,
        )
        if not publish_resp.ok:
            data = _safe_json(publish_resp)
            # 실제로는 올라가 있었는데 오류를 돌려주는 경우 → 중복 게시를 막는다
            media_id = self.find_recent_post(caption)
            if media_id:
                return {"published_media_id": media_id, "container_id": container_id,
                        "note": "오류 응답이 왔지만 실제로는 올라가 있었어요", "media_type": "REELS"}
            message = f"인스타그램 릴스 발행 실패: {explain_meta_error(data)}"
            if is_block_error(data):
                raise PublishBlocked(message)
            raise RuntimeError(message)

        return {"published_media_id": publish_resp.json().get("id"), "container_id": container_id,
                "media_type": "REELS"}

    def find_recent_post(self, caption: str, within_min: int = 15) -> str:
        """방금 올린 글(같은 캡션)이 최근 게시물에 있으면 그 ID를 돌려준다."""
        head = " ".join((caption or "").split())[:60]
        if not head:
            return ""
        time.sleep(8)
        try:
            data = self._get(f"{self.ig_user_id}/media", {"fields": "id,caption,timestamp", "limit": 5})
        except Exception:
            return ""
        now = datetime.now(timezone.utc)
        for m in data.get("data", []):
            if " ".join((m.get("caption") or "").split())[:60] != head:
                continue
            try:
                ts = datetime.strptime(m.get("timestamp", ""), "%Y-%m-%dT%H:%M:%S%z")
            except ValueError:
                continue
            if now - ts <= timedelta(minutes=within_min):
                return str(m.get("id", ""))
        return ""

    def refresh_long_lived_token(self) -> dict[str, Any]:
        """Instagram Login 60일 장기 토큰을 만료 전에 갱신한다."""
        self._validate_credentials()
        resp = requests.get(
            "https://graph.instagram.com/refresh_access_token",
            params={
                "grant_type": "ig_refresh_token",
                "access_token": self.access_token,
            },
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()
