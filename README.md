# VisualReflex

눈앞으로 날아오는 공을 보고 정체를 알아차리기 전에 몸을 피하는 반응에서 출발한 컴퓨터 비전 연구 프로젝트입니다. 영상에서 물체의 움직임과 크기 변화를 읽어 충돌 위험과 접근 방향을 얼마나 일찍 판단할 수 있는지 연구합니다.

**현재 공개하는 도구는 [VisualReflex Studio 0.2.0](research-app/README.md)입니다.** Ubuntu에서 촬영 영상을 관찰·편집하고, 사건 판독과 데이터 분할을 검토하고, 연구 입력을 검증할 수 있습니다. GUI와 CLI가 같은 영상 처리와 검증 코드를 사용합니다.

[설치와 첫 실행](research-app/README.md#환경-설정) · [GUI 안내](research-app/docs/START.md) · [CLI 안내](research-app/docs/CLI.md) · [검증 범위](research-app/docs/VALIDATION.md) · [개발 인수인계](research-app/docs/HANDOFF.md)

## 연구 질문

- 물체의 종류를 분류하기 전에 어떤 시각 단서로 위험과 근접 통과를 구별할 수 있을까요?
- 어떤 방법으로 미탐·오경보와 입력부터 판단까지 걸리는 시간을 함께 줄일 수 있을까요?
- 제한된 연산 자원에서 접근 방향과 공간적 위치를 어느 정도 신뢰할 수 있을까요?

앞으로 같은 영상과 시간 조건에서 고전 컴퓨터 비전 기법과 학습 모델, 이들의 조합을 비교할 예정입니다. 알고리즘, 보호 범위와 위험 기준, 최종 평가 자료와 하드웨어는 아직 선정하지 않았습니다. **위험 탐지 성능이나 실제 회피 성공률은 측정하지 않았습니다.**

## 촬영 자료 없이 시작하기

[앱 환경](research-app/README.md#환경-설정)을 준비한 뒤 저장소 루트에서 실행하세요. 창에서 **모의 예제 만들기**를 선택하면 [공과 보호면](research-app/docs/DEMO.md)을 관찰하며 편집과 주석을 연습할 수 있습니다.

```sh
./scripts/studio
```

터미널에서는 [모의 연속 영상 15편](research-app/docs/STUDY_DEMO.md)으로 판독 대기 현황과 판본의 연구 적격성을 확인할 수 있습니다. 기존 프로젝트와 구분하려고 실행할 때마다 새 폴더를 만듭니다.

```sh
mkdir -p artifacts
work=$(mktemp -d "$PWD/artifacts/study-XXXXXXXX")
p="$work/연습.vrstudio"
./scripts/vr -p "$p" study demo --apply
./scripts/vr -p "$p" project status
./scripts/vr -p "$p" dataset fitness --version '모의 연속 01' --summary
```

524장을 순방향으로 읽을 수 있는 예제입니다. 접촉·위험 주석은 모의 생성 조건에 따른 기록이며, 사건 12건과 일반 관측 3구간의 독립 판독은 대기 중입니다. 실제 촬영 시계나 접촉 측정이 필요한 연구에는 이 자료로 결론을 낼 수 없습니다.

## Studio로 준비할 수 있는 자료

| 하려는 일 | 작업 경로 |
|---|---|
| 접근을 관측하고 편집 조건 바꾸기 | [표시 시각·원본 대조](research-app/docs/VIDEO.md) → [물체 분리와 배경 복원](research-app/docs/MOTION.md) → [경로·배속·화면 조건](research-app/docs/SERIES.md) |
| 실사 정답의 근거 검토하기 | [촬영 계획과 규약](research-app/docs/STUDY.md) → [계측 시계](research-app/docs/CAPTURE.md) → [사건 주석](research-app/docs/ANNOTATION.md) → [독립 판독과 조정](research-app/docs/READING.md) |
| 데이터셋 고정과 재현 | [분할 누수](research-app/docs/SPLIT.md) → [연구 적격성](research-app/docs/FITNESS.md) → [사건별 입력](research-app/docs/INPUTS.md) 또는 [전체 연속 입력](research-app/docs/STREAM.md) |
| 반복 작업과 데이터 보존 | [일괄 실행과 재개](research-app/docs/BATCH.md) → [전체 백업과 복구](research-app/docs/RECOVERY.md) |

한 시점의 화면 이동이나 합성 경로만으로 실제 공간 속도와 충돌 여부를 확정하지 않습니다. 미작업, 판단 불가, 확인된 비위험을 구분합니다. 실제 연구에는 별도의 실사 촬영과 공통 시계, 계측 근거, 독립 판독이 필요합니다.

## 에이전트에게 요청하기

Codex에서 이 저장소를 열고 프로젝트 경로, 원하는 결과와 변경 범위를 알려 주세요. 저장소에 포함한 스킬을 이름으로 호출할 수도 있습니다. CLI는 별도 화면 없이 실행되며 `--json`으로 결과와 근거를 제공합니다.

| 프로젝트 스킬 | 자연어 요청 예시 |
|---|---|
| [`$visualreflex-analyze-video`](.agents/skills/visualreflex-analyze-video/SKILL.md) | “이 폴더에서 중복·손상 영상을 찾고, 반입하기 전에 스트림과 표시 시각을 정리해 줘.” |
| [`$visualreflex-edit-video`](.agents/skills/visualreflex-edit-video/SKILL.md) | “연습 사본에서 좌우 진입을 0.5배와 2배로 만들고 마지막 표본과 가림을 원본과 대조해 줘.” |
| [`$visualreflex-review-labels`](.agents/skills/visualreflex-review-labels/SKILL.md) | “미탐 목록에서 찾을 수 없는 ID와 판단이 보류된 사건을 나누고 검토 시트를 만들어 줘. 주석은 유지해 줘.” |
| [`$visualreflex-build-dataset`](.agents/skills/visualreflex-build-dataset/SKILL.md) | “모의 연속 01의 분할 간 유사 후보를 확인하고 오경보율을 계산할 수 있는지 근거를 알려 줘.” |

## 저장소 구성

| 위치 | 역할 |
|---|---|
| [research-app/](research-app/) | Studio의 처리 코드, GUI, CLI, 테스트, 실행 스크립트, 문서와 잠금 파일 |
| [.agents/skills/](.agents/skills/) | 저장소 전체에서 쓰는 연구 작업 절차 |
| [scripts/](scripts/) | 루트에서 사용하는 두 실행기 |
| [AGENTS.md](AGENTS.md) | 협업 원칙과 연구 기록 기준 |
| `data/`, `artifacts/` | 로컬 데이터와 산출물을 두는 위치. Git 추적에서 제외 |

향후 알고리즘과 실험 코드는 연구 지원 앱과 분리해 관리합니다. 실제 촬영 자료와 사용자 프로젝트는 이 저장소에 포함하지 않습니다. 소스에 별도의 라이선스는 아직 지정하지 않았습니다.
