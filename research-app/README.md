# VisualReflex Studio 0.2.2

촬영 영상을 한 장씩 관찰하고, 조건을 바꾼 영상을 만들고, 검수한 근거와 함께 연구 데이터를 준비하는 Ubuntu용 로컬 앱입니다. GUI는 사람이 영상과 판독 근거를 확인할 때, CLI와 저장소 스킬은 같은 처리를 반복하고 결과를 검증할 때 사용합니다.

[프로젝트 소개](../README.md) · [GUI 안내](docs/START.md) · [CLI 명령](docs/CLI.md) · [백업과 복구](docs/RECOVERY.md) · [검증 기록](docs/VALIDATION.md) · [인수인계](docs/HANDOFF.md)

**0.2.0과 0.2.1 사용자는 평가 전에 기존 판본을 다시 검사하세요.** 0.2.2부터 같은 사건의 여러 판독에서 접촉·위험 시각이 서로 맞지 않으면 평가를 보류하고, 촬영 순서가 뒤집힌 일반 관측 시간은 오경보 집계에서 제외합니다. 라벨 제출·승인 시 관련 영상 파일도 다시 검사합니다. [기존 자료 재검사](docs/HANDOFF.md#기존-자료-재검사)에서 기록 보존과 영향 범위를 확인하세요.

## 환경 설정

저장소 전체를 받은 후 `cd research-app`으로 이동합니다. 이 페이지의 명령은 모두 그 폴더에서 실행합니다. **Python 3.12와 uv가 이미 있는 새 작업 사본**에서 전용 환경을 준비합니다. 설치 과정에서 [잠금 파일](uv.lock)의 패키지를 가져올 수 있습니다.

```sh
uv venv --python 3.12 --no-python-downloads .venv
uv sync --frozen --no-build --no-dev --no-install-project --python .venv/bin/python
./scripts/studio --version
./scripts/vr --json system info
```

- 확인한 환경은 Ubuntu 26.04.1 x86-64, Python 3.12.16, SQLite 3.55.0, PySide6 Essentials 6.12.1, PyAV 19.1.0, OpenCV headless 5.1.0.95, NumPy 2.5.5입니다. FFmpeg 라이브러리는 PyAV를 통해 사용합니다. 별도 ffmpeg 실행 파일은 필요하지 않습니다.
- 실행기는 `research-app/.venv`를 우선하며 기존 작업 사본의 루트 `.venv`도 지원합니다. 기존 프로젝트 환경을 지우거나 전역 Python을 변경할 필요가 없습니다. 가상환경을 활성화하지 않아도 됩니다.
- 저장소 루트에서도 `./scripts/studio`와 `./scripts/vr`를 실행할 수 있습니다. 경로 인수는 호출한 폴더를 기준으로 해석합니다. 일부 [CLI 실습](docs/CLI.md)은 저장소 루트에서 시작합니다.
- GUI는 디스플레이가 필요합니다. 터미널과 자동 검사는 그래픽 세션 없이도 실행할 수 있습니다. 프로젝트는 하드 링크와 덮어쓰기 없는 디렉터리 이동을 지원하는 Ubuntu 로컬 파일시스템에 둡니다.

## GUI로 한 사건 따라가기

```sh
./scripts/studio
```

처음에는 시작 화면에서 **모의 예제 만들기**를 선택합니다. 실제 촬영본은 새 프로젝트에서 가져오고 출처·사용권·세션을 기록합니다. **F1**은 해당 작업의 도움말을 엽니다. 바로가기는 `./scripts/python scripts/make_launcher.py`로 저장소 루트의 `artifacts/`에 만듭니다. 이 파일은 로컬 경로를 담습니다. 폴더를 옮겼다면 이전 바로가기를 따로 보관하고 다시 생성하세요.

| 단계 | 화면에서 할 일 |
|---|---|
| 장면 찾기 | [관찰실](docs/VIDEO.md)에서 **← →**로 이동하고 **I**, **O**, **S**로 구간을 저장합니다. GUI의 1~6장은 CLI 순번 `[0, 6)`입니다. **Shift+D**로 [측정한 촬영 시계](docs/CAPTURE.md)를 연결합니다. |
| 실험 영상 만들기 | **E**로 편집하고 **Ctrl+J**로 화면 조건을 조합합니다. [물체 분리와 배경 복원](docs/MOTION.md) 후 **Ctrl+M**으로 [경로와 배속](docs/SERIES.md)을 선택합니다. **C**에서 원본과 경계·잔상·마지막 표본을 비교합니다. |
| 사건 주석과 판독 | **A**에서 [충돌과 위험](docs/ANNOTATION.md)을 각각 기록합니다. 작성한 초안을 제출하고 검수합니다. [촬영·판정 규약과 의뢰](docs/STUDY.md)를 준비하면 **Shift+A**에서 [독립 판독과 조정](docs/READING.md)을 진행할 수 있습니다. |
| 선별과 검증 | **B**에서 [검색과 통계](docs/CATALOG.md), [중복 후보](docs/DUPLICATES.md), [분할 누수](docs/SPLIT.md), [연구 적격성](docs/FITNESS.md)을 확인합니다. 과제와 대상이 맞을 때만 판본을 고정합니다. |
| 출력과 재현 | [사건 자료](docs/DATASETS.md)는 장별 PNG·JSONL·CSV·[COCO](docs/COCO.md)를 대조합니다. [연속 입력](docs/STREAM.md)은 CLI로 내보내고 판본과 지문을 검증해 순방향으로 읽습니다. |

표시 시간은 실제 촬영 시계와 다를 수 있습니다. 화면 움직임과 실공간 접근 방향, 합성 속도와 실제 속도를 구분합니다. 접촉, 위험과 시각은 각각 근거를 확인하고 판단할 수 없으면 사유를 기록합니다. 미작업이나 판단 불가를 비위험으로 채우지 마세요.

## CLI로 연속 입력 시험하기

```sh
mkdir -p ../artifacts
work=$(mktemp -d "$PWD/../artifacts/study-XXXXXXXX")
p="$work/연습.vrstudio"
./scripts/vr -p "$p" study demo --apply
./scripts/vr -p "$p" study cases --status pending
./scripts/vr -p "$p" dataset fitness --version '모의 연속 01' --summary
./scripts/vr -p "$p" --json duplicates list --cross-split '모의 연속 01' --scan --pending
```

[모의 연속 01](docs/STUDY_DEMO.md)에는 원본 15편, 가상 사건 12건, 일반 관측 3구간이 있습니다. 독립 판독을 제출하기 전 상태에서 아래 명령을 같은 셸에서 차례로 실행하세요. 각 명령이 성공한 뒤에 다음 명령으로 넘어갑니다.

```sh
out="$work/연속.vrstream"
./scripts/vr -p "$p" --json stream export '모의 연속 01' --out "$out" > "$work/export.json"
pin=$(./scripts/python -c 'import json,sys; print(json.load(sys.stdin)["result"]["manifest_sha256"])' < "$work/export.json")
./scripts/vr -p "$p" stream verify '모의 연속 01' "$out" --sha256 "$pin"
./scripts/python scripts/read_stream.py "$out" --split train --sha256 "$pin"
```

전체 524장 중 학습 입력은 171장입니다. `--split val`은 172장, `--split test`는 181장입니다. 폴더에는 비공개 정답도 들어 있습니다. 알고리즘에는 [현재 장의 네 필드](docs/STREAM.md#알고리즘에-전달하는-값)만 전달합니다. 검증된 사건 중심 입력과 정답을 읽는 경로는 [Samples](docs/INPUTS.md)입니다. 두 방식 모두 실제 위험 탐지나 경보 시간의 성능을 측정하지 않습니다.

## 자동화와 에이전트

```sh
./scripts/vr system commands --query 검수
./scripts/vr --json batch run --help
./scripts/vr -p "$p" project verify
```

- `--json`은 표준 출력 한 줄, `--progress`는 표준 오류입니다. 큰 결과는 파일에 저장하고 필요한 필드만 읽습니다. [검토 시트](docs/CLI_REVIEW.md), [조건별 편집](docs/CLI_EDIT.md), [판본과 출력](docs/CLI_DATASET.md)별 예제가 있습니다.
- `--apply`는 프로젝트 변경을 실행합니다. 조회와 새 파일 출력에는 필요하지 않습니다. GUI가 해당 프로젝트를 연 동안은 CLI 변경이 차단됩니다. **시작 화면으로** 돌아간 뒤 최신 상태와 [일괄 처리 입력](docs/BATCH.md)을 다시 확인합니다.
- Codex에서 저장소나 앱 폴더를 엽니다. [스킬 네 개와 요청 예시](../README.md#에이전트에게-요청하기)를 참고하세요. 예를 들어 “이 폴더의 연습 프로젝트에서 검수 대기 사건과 일반 구간을 나눠 줘. 판독 결과는 변경하지 마.”라고 요청할 때 실제 프로젝트 경로도 전달합니다. 스킬 이름을 직접 지정할 수도 있습니다. [발견과 사용 시험](docs/CLI_VALIDATION.md)에서 범위를 확인하세요.

## 자료 보관과 장애 복구

`.vrstudio`는 SQLite 원장과 관리 사본이 있는 **폴더**입니다. 원본과 무손실 파생 영상, 내보내기 중 임시 파일까지 담을 여유 공간을 확보합니다. 로컬 데이터와 결과는 루트 `data/`, `artifacts/`에 보관하고 외부 공유 전 사용권·인물·메모·경로를 확인합니다.

**프로젝트 → 프로젝트 전체 백업**으로 `.vrbackup`을 만들고, 다른 경로에 복원해 `project verify`로 확인합니다. `.vrset`은 한 판본을 복원합니다. 연구용 출력만으로 프로젝트 전체를 복구할 수 없습니다. 비정상 종료 후에는 SQLite 로그와 임시 파일을 먼저 보존하고 [정상 백업·중단 복구 절차](docs/RECOVERY.md)를 따르세요.

## 검증과 개발

```sh
./scripts/python scripts/check.py
```

[자동 검사와 선택적 실사 파일](docs/VALIDATION.md), [CLI·GUI 통합 실습](docs/CLI_VALIDATION.md), [처리 규모와 성능](docs/SCALE.md), [대량 작업과 강제 종료 검사](docs/BULK.md)를 구분해 실행합니다. 자동 검사는 촬영 자료를 내려받지 않습니다. 기록은 루트 `artifacts/qa/`에 남습니다.

핵심 처리는 [src/visualreflex](src/visualreflex/), 화면과 명령 처리는 각각 [ui](src/visualreflex/ui/), [cli](src/visualreflex/cli/)에서 관리합니다. 시작 전 [협업 지침](../AGENTS.md)과 [현재 인수인계](docs/HANDOFF.md)를 확인하세요.
