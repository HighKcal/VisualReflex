---
name: visualreflex-analyze-video
description: VisualReflex Studio 프로젝트 진척, 촬영 폴더 정리, 영상 프레임·시각·움직임 분석과 원본 비교, 시각 근거 추출에 사용한다. 일반 미디어 재생이나 충돌 모델 개발에는 사용하지 않는다.
---

# 영상과 시각 확인

저장소 루트 또는 research-app의 `./scripts/vr -p "$P" --json` 뒤에 명령을 붙인다. P는 사용자 지정 프로젝트 폴더다. 프로젝트가 여럿이고 구분할 근거가 없으면 읽기 조회로 후보를 제시한다. 단순 조사 중에는 프로젝트를 바꾸지 않는다. 출력은 관리 폴더 밖 새 경로를 사용한다.

- **현재 상태**는 `project status`로 영상·사건·라벨 단위를 나눈다. `video list --unworked`로 활성 기록이 없는 영상, `label list --filter pending`으로 검수가 필요한 주석을 찾는다. `unknown`은 해당 판단 불가다. 비위험은 명시된 `safe`와 승인 근거가 있어야 한다. 결과가 많으면 `--limit`과 `next_offset`을 이용한다.
- **새 폴더**는 프로젝트 없이 `./scripts/vr --json video inspect "$DIR" --recursive`로 조사한다. `--deep`으로 지문·디코딩 장수와 고유 파일·스트림 수(`unique_streams`), 같은 입력의 첫 위치(`duplicate_of`, 0부터)를 확인한다. 영상 스트림 번호는 파일별로 확인한다. 새 작업이 요청됐다면 `project create --apply`, `video import "$DIR" --recursive --apply` 순으로 관리 사본을 만든다. 출처·세션·사용권은 알려진 값만 지정한다. 미확인 영상과 실패 파일을 빠뜨리지 않는다. 반복 반입은 기존 정보를 보존한다.
- **순간 찾기**는 `video info ID`, `mark list ID`와 라벨 검색으로 시작한다. `review sheet ID --samples 6 --out NEW`의 실제 PNG를 열고 구간을 좁혀 `--start A --stop B`로 연속 확인한다. 자동 표본 사이를 봤다고 보고하지 않는다. 화면의 1~6번은 순번 [0, 6)이다. `frame list ID --time 1/3 --stats`는 표시 중이던 장이다. FPS 곱셈으로 순번을 추산하지 않는다.
- **이동 확인**은 `label trace LABEL --kind box` 또는 `point`로 좌표의 근거·공백을 읽는다. 시트에서 `--label LABEL --focus`로 확대한다. 상자 좌표는 영상 표시 픽셀의 경계, 점은 중심이다. 잘린 시트의 픽셀을 그대로 영상 좌표로 쓰지 않는다. 표시 초당 변화량, 센서 노출 시각(`clock show`), 실제 공간 속도는 구분한다. 측정되지 않은 노출이나 충돌은 확정하지 않는다.
- **대조와 출력**은 직계 편집본이면 `review compare A B --mode source --frames I,J --out NEW`, 여러 시점이면 `sync show A B`의 기준점과 잔차를 확인한 후 `--mode sync`를 쓴다. 단순 표시 초 비교는 `elapsed`로 밝힌다. 시트는 검토 전용이다. 무표시 장은 `frame extract ID --start A --stop B --out NEW` 후 `frame verify ID NEW`로 대조한다.

표본 PNG는 한 번에 한두 장씩 직접 연다. `review verify DIR --sha256 HASH`에 생성 응답의 `manifest_sha256`을 넣으면 원본과 시트를 다시 대조한다. 손상·누락과 정상 무관측을 구분한다. 일부 파일만 실패한 종료 7도 `error.details.items`에서 경로별로 대조한다. 보고에 영상 ID, 장 구간과 PTS, 확인한 장, 이미지·목록 경로, 직접 본 사실과 추정의 근거를 남긴다. 더 필요한 명령만 `--help` 또는 [검토 자료 안내](../../../research-app/docs/CLI_REVIEW.md)에서 찾는다.
