# 청약 릴스 자동 실행 파일 (설치용)

이 폴더의 두 파일은 GitHub Actions에서 **③ 청약 릴스 만들기 / 릴스 발행**을 쓰기 위한 워크플로입니다.
지금 저장소의 `.github/workflows/` 에는 아직 없습니다.
(Pickle의 GitHub 연결에 `Workflows` 쓰기 권한이 없어 자동으로 올리지 못했습니다.)

## 설치 방법 (GitHub 웹에서 1분)

1. 저장소 → **Add file → Create new file**
2. 파일 이름에 `.github/workflows/reels.yml` 을 입력
3. 이 폴더의 [`reels.yml`](reels.yml) 내용을 통째로 붙여넣기 → **Commit changes**
4. 같은 방법으로 `.github/workflows/publish.yml` 을 열어 이 폴더의 [`publish.yml`](publish.yml) 내용으로 바꾸기
   (기존 파일은 지우지 말고 내용만 교체하세요. `올릴 형식` 선택지가 추가됩니다.)

설치하면 **Actions** 목록에 **③ 청약 릴스 만들기**가 생기고, 매일 오전 8시 40분(한국시간)에 기다리는 카드 앞 3개를 자동으로 영상으로 만듭니다.
**② 청약 카드 인스타 올리기** 화면에는 `올릴 형식`(4컷 카드 / 릴스) 선택이 생깁니다.

> 권한(`Workflows: Read and write`)을 켜 주시면 다음번에 이 파일들을 `.github/workflows/` 로 바로 올려 드립니다.

## 설치 전에도 쓸 수 있는 것

PC에서 직접 만들 수 있습니다 (ffmpeg 필요).

```
cd program
pip install -r requirements.txt
python make_reels.py --numbers 1                 # 릴스 만들기
python publish.py --numbers 1 --media reels      # 인스타 릴스로 올리기
```
