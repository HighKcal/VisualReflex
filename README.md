# VisualReflex

눈앞으로 날아오는 공을 보고 정체를 알아차리기 전 몸을 피하는 반응에서 출발한 컴퓨터 비전 연구 프로젝트입니다. 영상의 어떤 단서로 충돌 가능성과 접근 방향을 일찍 판단할 수 있는지 연구합니다.

## 연구 질문

- 같은 영상에서 얼마나 이른 시점에 위험을 판별할 수 있을까요?
- 위험을 놓치는 빈도와 불필요한 경보, 입력부터 판단까지의 지연은 어떻게 함께 변할까요?
- 연산 자원이 제한된 환경에서 어느 정도의 방향·위치 정보까지 신뢰할 수 있을까요?

현재 단계에서는 **연구 데이터를 준비하고 검증하는 도구**를 제공합니다. 탐지 알고리즘, 실제 위험 기준, 평가용 데이터와 하드웨어는 연구자가 별도로 결정합니다. 탐지 성능과 회피 성공률은 아직 측정하지 않았습니다.

## 시작하기

[VisualReflex Studio](research-app/README.md)는 로컬 GUI와 CLI가 같은 프로젝트를 사용하는 Ubuntu용 앱입니다. [환경 설정](research-app/README.md#환경-설정)을 마친 뒤 저장소 루트에서 실행합니다.

```sh
./scripts/studio
./scripts/vr --json system info
./scripts/vr system commands --query 검수
```

처음에는 촬영 자료 없이 [모의 예제](research-app/docs/DEMO.md)로 시작할 수 있습니다. [영상 관찰](research-app/docs/VIDEO.md), [물체 편집](research-app/docs/MOTION.md), [사건과 검수](research-app/docs/ANNOTATION.md), [분할과 복원](research-app/docs/DATASETS.md)을 따라가세요.

## 에이전트 활용

Codex에서 저장소 폴더를 열고 프로젝트 경로와 작업을 알려 주세요. 예를 들어 “연습 프로젝트에서 검수할 사건과 근거 프레임을 정리해 줘. 원본과 주석은 변경하지 마.”라고 요청할 수 있습니다. [CLI 사용법](research-app/docs/CLI.md)도 함께 제공합니다.

| 요청 | 프로젝트 스킬 |
|---|---|
| 현황·영상 수집·시간·시각 자료 | [`$visualreflex-analyze-video`](.agents/skills/visualreflex-analyze-video/SKILL.md) |
| 조건별 편집·물체 이동·재현 | [`$visualreflex-edit-video`](.agents/skills/visualreflex-edit-video/SKILL.md) |
| 라벨 이력·근거·검수·미탐 목록 | [`$visualreflex-review-labels`](.agents/skills/visualreflex-review-labels/SKILL.md) |
| 선별·누수·편향·판본·출력 | [`$visualreflex-build-dataset`](.agents/skills/visualreflex-build-dataset/SKILL.md) |

## 저장소 구성

| 위치 | 역할 |
|---|---|
| [research-app/](research-app/) | Studio의 처리 코드, GUI, CLI, 테스트, 문서, 환경 명세 |
| [.agents/skills/](.agents/skills/) | 프로젝트 단위 작업 절차 |
| [scripts/](scripts/) | 루트에서 쓰는 GUI·CLI 실행기 |
| [AGENTS.md](AGENTS.md) | 협업 원칙과 연구 기록 기준 |
| `data/`, `artifacts/` | 로컬 연구 자료와 결과 보관 장소. Git에서 제외 |

향후 실험과 알고리즘은 Studio와 분리해 관리합니다. 물리적 정답을 세우려면 보호 대상과 범위, 촬영 시계와 측정 오차, 별도 검수 근거가 필요합니다. 단일 화면의 이동·합성 경로만으로 실제 거리나 충돌 여부를 확정하지 않습니다. [검증 범위](research-app/docs/VALIDATION.md)와 [개발 인수인계](research-app/docs/HANDOFF.md)를 참고하세요.
