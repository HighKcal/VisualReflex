---
name: visualreflex-analyze-video
description: VisualReflex Studio 프로젝트 진척, 촬영 폴더 정리, 프레임·촬영 시계·움직임 분석과 동기화 비교, 시각 근거 추출에 사용한다. 일반 미디어 재생이나 충돌 모델 개발에는 사용하지 않는다.
---

# 영상과 시각 확인

저장소 루트 또는 research-app의 `./scripts/vr -p "$P" --json` 뒤에 명령을 붙인다. P는 사용자 지정 프로젝트 폴더다. 프로젝트가 여럿이고 구분할 근거가 없으면 읽기 조회로 후보를 제시한다. 더 깊은 작업 폴더에서는 `"$(git rev-parse --show-toplevel)/scripts/vr"`로 실행한다. 조회 중에는 프로젝트를 바꾸지 않는다. 출력은 관리 폴더 밖 새 경로를 사용한다.

- **현재 상태**는 `project status`로 영상·사건·라벨 단위를 나눈다. `video list --unworked`로 활성 기록이 없는 영상, `label list --filter pending`으로 검수가 필요한 주석을 찾는다. `unknown`은 해당 판단 불가다. 비위험은 명시된 `safe`와 승인 근거가 있어야 한다. 독립 판독 의뢰는 `study cases`로 따로 집계한다. 결과가 많으면 `--limit`과 `next_offset`을 이용한다.
- **새 폴더**는 프로젝트 없이 `./scripts/vr --json video inspect "$DIR" --recursive`로 조사한다. `--deep`으로 지문·디코딩 장수와 고유 파일·스트림 수(`unique_streams`), 같은 입력의 첫 위치(`duplicate_of`, 0부터)를 확인한다. 첫 경로가 대표 원본인지, 영상 스트림 번호가 맞는지 파일별로 확인한다. 세션이 다르면 반입을 나눈다. [등록부터 시트 대조까지 일괄 실행](../../../research-app/docs/BATCH.md#한-촬영본을-등록하고-검토-시트-대조하기)할 수 있다. 새 작업이 요청됐다면 `project create --apply`, `video import "$DIR" --recursive --apply` 순으로 관리 사본을 만든다. 출처·세션·사용권은 알려진 값만 지정한다. 미확인 영상과 실패 파일도 보고한다. `excluded_managed_count`가 있으면 `excluded_managed`의 경로와 식별 파일을 확인한다. 건너뛴 폴더 안의 영상 수를 추산하지 않는다. 직접 지정한 파일에 `import_blocked`가 있으면 별도 원본 경로를 확인한다. 보호 파일을 바꾸거나 사본으로 차단을 우회하지 않는다. 반복 반입은 기존 정보를 보존한다.
- **순간 찾기**는 `video info ID`, `mark list ID`와 라벨 검색으로 시작한다. `review sheet ID --samples 6 --out NEW`의 실제 PNG를 열고 구간을 좁혀 `--start A --stop B`로 연속 확인한다. 자동 표본 사이를 봤다고 보고하지 않는다. 화면의 1~6번은 순번 [0, 6)이다. `frame list ID --time 1/3 --stats`는 표시 중이던 장이다. FPS 곱셈으로 순번을 추산하지 않는다.
- **이동 확인**은 `label trace LABEL --kind box` 또는 `point`로 좌표의 근거·공백을 읽는다. 출처는 한 장의 점·박스가 공유한다. 일부만 수동 수정했을 수 있으니 보간 등 미래 장 의존 여부는 이력과 메모도 확인한다. 시트에서 `--label LABEL --focus`로 확대한다. 상자 좌표는 영상 표시 픽셀의 경계, 점은 중심이다. 잘린 시트의 픽셀을 그대로 영상 좌표로 쓰지 않는다. 표시 초당 변화량, 센서 노출 시각(`clock show`), 실제 공간 속도는 구분한다. 누락·중복·역행 PTS와 추정 시각을 구분한다. 편집본은 PTS가 정상이어도 `frame list`에서 `estimated_time`을 확인한다. 촬영 시계의 미상·누락, 화면 밖, 실패를 비위험으로 채우지 않는다.
- **대조와 출력**은 직계 편집본이면 `review compare A B --mode source --frames I,J --out NEW`, 여러 시점이면 `sync show A B`의 기준점과 잔차를 확인한 후 `--mode sync`를 쓴다. 이 대응은 표시 기준이다. 복수 시점 의뢰는 `study cases --details`의 `reference_time`에서 공통 시계·노출 기준과 실제 대응 장의 `examples`, `worst_pair`를 대조한다. `overlap`만으로 동시성이나 촬영 정밀도를 단정하지 않는다. 시각 비교에는 ns 정수를 보존하는 파서를 쓴다. 단순 표시 초 비교는 `elapsed`로 밝힌다. 시트는 검토 전용이다. 무표시 장은 `frame extract ID --start A --stop B --out NEW` 후 `frame verify ID NEW`로 대조한다.

조기 경보용이면 사건의 시작·길이가 단서가 되므로 전체 원본 분할과 일반 관측 구간을 확인한다. `dataset fitness --version ID --summary`로 시간·검수 제약을 좁힌 뒤 [연속 입력](../../../research-app/docs/STREAM.md)을 참조한다. `observable_ns`는 최초 관측부터 기준까지의 기회다. 실제 경보·지연은 따로 측정한다.

표본 PNG는 한 번에 한두 장씩 직접 연다. `review verify DIR --sha256 HASH`에 생성 응답의 `manifest_sha256`을 넣으면 원본과 시트를 다시 대조한다. 손상·누락과 정상 무관측을 구분한다. 일부 파일만 실패한 종료 7도 `error.details.items`에서 경로별로 대조한다. 보고에 영상 ID, 장 구간과 PTS, 확인한 장, 이미지·목록 경로, 직접 본 사실과 추정의 근거를 남긴다. 더 필요한 명령만 `--help` 또는 [검토 자료 안내](../../../research-app/docs/CLI_REVIEW.md)에서 찾는다.
