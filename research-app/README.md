# VisualReflex Studio

Ubuntu에서 실행하는 로컬 영상 연구 앱이다. 촬영 영상의 표시 시각을 한 장씩 확인하고 물체의 경로를 바꾼 영상을 만든다. 사건별로 관측과 충돌 판단의 근거를 검수한 뒤 원본과 모든 편집 세대를 묶어 학습·검증·시험 자료로 내보낸다. 실제 회피 제어와 모델 학습은 범위 밖이다.

## 환경 설정

저장소 루트에서 `cd research-app`으로 이동한다. 이 문서의 명령은 이 폴더 기준이다. [앱 외부 자료와 검증](docs/VALIDATION.md)에 쓰는 `data/real`과 `artifacts/qa`는 저장소 루트에 둔다. CLI 실습 문서의 명령은 따로 표시된 경우 저장소 루트에서 실행한다.

확인한 환경은 Ubuntu 26.04.1 Wayland, Python 3.12.16, uv, SQLite, PySide6-Essentials 6.12.1, PyAV 19.1.0, OpenCV headless 5.1.0.95, NumPy 2.5.5다. Qt가 화면을 그리고 OpenCV는 픽셀 처리만 맡는다. ffmpeg 실행 파일은 앱의 필수 조건이 아니다. 새 체크아웃에서만 설치 권한과 기존 Python 3.12를 확인하고 다음을 실행한다. 의존성 판본은 uv.lock에 고정했다.

```sh
uv venv --python 3.12 --no-python-downloads .venv
uv sync --frozen --no-build --no-dev --no-install-project --python .venv/bin/python
./scripts/studio --version
```

`scripts/python`은 앱의 `.venv`를 먼저 찾고 기존 체크아웃의 루트 `.venv`도 지원한다. 기존 전용 환경이 있으면 다시 설치할 필요가 없다. 실행기는 호출한 폴더를 바꾸지 않는다.

## 터미널과 AI 에이전트

저장소에서 `./scripts/vr`를 실행하면 같은 프로젝트를 GUI 없이 다룰 수 있다. [CLI 사용법](docs/CLI.md)에서 영상 조사·초안·일괄 작업을, [검토 시트](docs/CLI_REVIEW.md), [조건별 편집](docs/CLI_EDIT.md), [데이터셋](docs/CLI_DATASET.md)에서 각 절차와 검증 방법을 확인한다. 실행에는 기존 전용 환경을 쓴다.

```sh
./scripts/vr --help
./scripts/vr system commands --query 검수
./scripts/vr --json system info
```

새 Codex 채팅에서 프로젝트 경로와 함께 “이 프로젝트를 변경하지 말고 사건별 검수 진척과 접촉을 판단할 수 없는 이유를 정리해 줘.”처럼 요청한다.

| 요청 | 프로젝트 스킬 |
|---|---|
| 현황·영상 수집·시간·시각 자료 | [`$visualreflex-analyze-video`](../.agents/skills/visualreflex-analyze-video/SKILL.md) |
| 조건별 편집·물체 이동·재현 | [`$visualreflex-edit-video`](../.agents/skills/visualreflex-edit-video/SKILL.md) |
| 라벨 이력·근거·검수·미탐 목록 | [`$visualreflex-review-labels`](../.agents/skills/visualreflex-review-labels/SKILL.md) |
| 선별·누수·편향·판본·출력 | [`$visualreflex-build-dataset`](../.agents/skills/visualreflex-build-dataset/SKILL.md) |

[Codex 스킬 안내](https://developers.openai.com/codex/skills/)를 참고한다. 자동 선택되지 않으면 스킬 이름과 위 표의 `SKILL.md` 경로를 요청에 넣어도 된다. [카탈로그 확인 절차](docs/CLI_VALIDATION.md)도 제공한다.

조회에는 `--apply`가 필요 없다. 프로젝트를 만들거나 수정할 때만 붙인다. CLI에서 작성한 초안은 Studio에서 사람이 근거를 검토해 승인한다. 시연은 실습 프로젝트의 창을 닫고 새 경로로 복사하거나 별도 모의 프로젝트로 진행한다.

## 실행

처음에는 아래의 환경 재현 절차에 따라 전용 환경을 준비한다.

```sh
./scripts/studio
```

시작 화면에서 **모의 예제 만들기**를 누르면 연습 프로젝트가 생긴다. 기존 프로젝트는 폴더를 창에 놓거나 인수로 전달한다.

Ubuntu 바로가기는 `./scripts/python scripts/make_launcher.py`로 만든다. 절대 경로를 쓰므로 저장소를 옮기면 기존 바로가기를 별도 보관한 뒤 다시 만든다. 시스템 메뉴는 변경하지 않는다.

## 첫 작업

**F1** 또는 **?**로 앱 안에서 [시작 안내](docs/START.md)를 열 수 있다. 촬영 파일이 없으면 [연습 예제](docs/DEMO.md)로 검수와 분할을 먼저 확인한다.

1. **새 프로젝트**를 만들고 **가져오기**로 영상을 고른다. D에서 출처·세션·용도·사용권을 확인한다.
2. 스페이스바로 재생을 멈추고 화살표로 한 장씩 이동한다. I·O로 양쪽 끝을 지정하고 S로 구간을 저장한다.
3. E에서 **Ctrl+J**로 밝기·잡음·해상도·배속 등을 조합한다. 물체를 분리한 뒤에는 **Ctrl+M**으로 여러 경로와 물체 속도를 조합할 수 있다. **목록 생성** 후 C로 대조한다. **Shift+E**로 만든 조건을 다시 편집할 수 있다.
4. A에서 사건·대상·위치·접촉·위험의 근거를 기록한다. **Ctrl+G**로 위치 변화를 대조하고 초안 저장, 제출, 검수 순으로 진행한다.
5. B에서 조건별로 영상과 주석을 찾고 중복 후보와 미검수·제외 사유를 검토한다.
6. **분할 · 누수 검사**에서 과제와 비중을 적용한다. **분할 구성표**에서 독립 사건, 판단 불가, 입력 장수와 박스 수를 확인하고 **판본 고정**을 누른다.
7. **고정 판본 · 내보내기**에서 연구용 폴더와 로컬 보관본을 저장한다. 시작 화면에서 보관본을 새 폴더로 복원한 뒤 B에서 **전체 무결성 검사**와 **연구용 파일 검증**을 실행한다.

**판단 불가·미작업·비위험을 구분한다.** 촬영 시계와 실제 접촉을 증명할 자료가 없는 공개 실사 예제는 관측 과제로 고정했다. 화면에서 이동한 공은 합성 자료다. 임의로 실제 충돌이나 비위험을 확정하지 않는다.

`.vrset`은 영상과 이력을 담은 비공개 판본 복원용 폴더다. 연구용 출력만 보관하면 미작업 자료, 제외된 영상과 이전 수정 이력을 복구할 수 없다.

- [관찰실 사용법과 시각의 의미](docs/VIDEO.md), [추출 PNG와 영상 대조](docs/VIDEO.md#추출-png와-영상-대조)
- [물체 분리·배경 복원](docs/MOTION.md), [경로·물체 배속](docs/SERIES.md), [화면·시간 조건 일괄 생성](docs/SERIES.md#화면과-시간-조건-조합)
- [사건 주석·검수](docs/ANNOTATION.md), [검색·정리](docs/CATALOG.md), [중복 후보](docs/DUPLICATES.md)
- [분할과 누수](docs/SPLIT.md), [연구용 내보내기·복원](docs/DATASETS.md), [COCO 박스](docs/COCO.md), [RGB 프레임 읽기](docs/INPUTS.md)
- [검증 기록과 실사 원본 정보](docs/VALIDATION.md)
- [개발 상태와 인수인계](docs/HANDOFF.md)

[연습 프로젝트와 RGB 입력 읽기](docs/INPUTS.md)에서 고정 판본을 내보내고 분할별로 확인한다.


## 테스트와 보관

화면 코드는 `src/visualreflex/ui`에 있고 영상·프로젝트 처리는 상위 패키지에 있다. 표준 unittest와 실제 Qt 위젯을 가상 화면에서 구동하는 검사다. 입력 파일은 자동으로 내려받지 않는다. 실사 의존 검사에는 [출처와 지문](docs/VALIDATION.md)이 같은 파일을 준비한다. 개발 검사 스크립트는 `artifacts/qa/runs/`에 실행 로그와 소스 사본을 남긴다.

```sh
./scripts/python scripts/check.py
```

프로젝트는 `.vrstudio` 폴더 안에 관리 사본과 SQLite 색인을 둔다. 원본과 무손실 파생본을 담을 디스크 공간을 확보한다. Ubuntu의 로컬 파일시스템에서 프로젝트 내부 하드 링크와 기존 대상을 덮어쓰지 않는 폴더 이동(`renameat2`)을 사용한다. 일부 이동식 디스크와 네트워크 공유에서는 지원하지 않을 수 있다. 백업할 때는 작업을 종료한 뒤 폴더 전체를 복사한다. 보관함으로 옮겨도 영상 파일과 계보는 유지된다. 컴퓨터 밖에 전달할 자료는 저작권, 인물과 장소 정보, 메모, 보조 카메라 사용 범위를 별도로 확인한다.
