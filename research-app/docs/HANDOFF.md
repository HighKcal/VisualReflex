# VisualReflex Studio 인수인계

**현재 앱은 0.2.2**이다. Ubuntu용 영상 관찰·편집·자료 준비 도구로 사용한다. 핵심 위험 탐지기와 전체 알고리즘 평가기는 앞으로 연구할 영역이다. [실행 방법](../README.md), [검증 범위와 재현](VALIDATION.md), [CLI와 스킬 실습](CLI_VALIDATION.md), [연구 적격성](FITNESS.md)을 먼저 확인한다.

## 기준과 호환성

- `828c075`는 별도 인수한 0.1.0의 공개 가능한 앱·CLI·스킬·검사 코드다. 실제 연구 자료, 로컬 실행 기록과 사적 경로는 제외했다. `df9116b`에서 Studio를 `research-app/`으로 분리했다. 새 개발은 [저장소 운영 원칙](../../AGENTS.md)을 따른다.
- GUI와 CLI는 [공통 패키지](../src/visualreflex/)를 호출한다. 루트의 두 실행기는 `research-app/scripts/`로 위임한다. 앱 전용 환경 우선, 기존 루트 환경 차순이다. 사용자 설정·설계 자료·데이터를 소스와 같이 이동하지 않는다. 출력은 로컬 `artifacts/` 아래 별도 실행 폴더에 둔다.
- 프로젝트 DB는 형식 3, CLI는 `visualreflex.cli/1`이다. 현재 16개 그룹 88개 명령을 `./scripts/vr --json system commands`로 확인한다. 새 의존성은 없다. 이전 편집의 배속 의미와 시간표를 유지한다.
- 판본 형식 `visualreflex.local/1`과 `/2`를 읽는다. 조사 이력·연속 입력·외부 분할 대조가 있는 판본에는 확장 형식 `/3`을 사용한다. 조사 원장은 기존 DB의 작업 표와 설정에 추가한다. **새 기록을 넣은 사본을 예전 앱에서 수정하지 않는다.** 이전 앱은 새 근거와 쓰기 잠금을 알지 못한다.
- [배치 기록](BATCH.md)의 `visualreflex.batch/1`은 보관 결과 확인만 가능하다. `/2`에서도 성공한 작업에 필요한 폴더 구성이 기록되지 않은 옛 회차는 재사용을 거부할 수 있다. 기존 기록을 지우지 말고 프로젝트와 대조한 뒤 새 목록을 만든다.

## 기존 자료 재검사

0.2.0 최종본 `45a53f4`와 0.2.1 최종본 `55593fd`에서 0.2.2로 올릴 때 DB를 변환하지 않는다. **승인·판독 이력, 촬영 시계, 판본이나 편집 설정을 소급해서 고치지 않는다.** 0.2.0은 새 규약의 선택 필드를 모른다. 새 기록을 추가하기 전에 프로젝트와 이전 출력, 사용한 앱 판본을 따로 보관한다.

1. `project verify`와 `study cases --details`로 무결성과 판독 원문을 확인한다. 이 응답에는 개인 판독이 있다. `direction_recognized`는 방향 표기만 검사한다. [방향 코드](STUDY.md)를 명시하지 않은 규약에서 기본 목록 밖의 자유 입력은 통계에서 빠진다. 규약을 보완해야 하면 새 판본에서 다시 의뢰한다.
2. `dataset fitness --version ID`로 **고정판도** 다시 검사한다. `agreed`·`adjudicated`는 판독 절차의 상태다. [대응 장과 사건의 시각](FITNESS.md#복수-시점-근거의-시간-보류)이 맞지 않거나 검증할 수 없으면 물리 판정과 일반 관측 시간은 보류한다. 연구자가 정한 `max_pair_skew_ns`가 없을 때의 범위 중첩은 동시성을 입증하지 않는다.
3. 기존 [연속 출력](STREAM.md)은 프로젝트 보관본과 따로 보존한다. 판정이 바뀌어 `truth.json` 대조가 실패할 수도 있다. 파일 훼손 여부와 구판의 판정 근거를 먼저 확인하고, **새 경로**에 같은 고정판을 다시 출력해 `stream verify`로 대조한다. 이전 실험을 재평가할 때 입력과 정답의 판본을 각각 기록한다.
4. 이미 만든 합성본은 `edit show VIDEO`의 [품질 요약](CLI_EDIT.md)으로 재검사한다. `alignment_fallbacks`는 제거 쪽만 나타낸다. `object_alignment_fallbacks`와 중복 없는 `alignment_fallback_frames`를 함께 보고 `review_ordinals`에 나온 출력 장을 실제 영상과 비교한다. 영상 생성 방법은 바꾸지 않았다.
5. 예전에 [경로 편집](MOTION.md) 도중 장이나 도구를 바꾼 경우 앞뒤 키와 재현 영상을 살핀다. [궤적](ANNOTATION.md)의 점·박스를 따로 수정한 경우 수동 표시와 보간·추적 근거를 이력과 대조한다. 이미 바뀐 키나 사라진 출처를 앱이 추정해 복구하지 않는다.

### 0.2.2에서 달라진 판단

`55593fd`에서 시작해 `75b83c1`의 구현·테스트로 [691건과 실사 대조](VALIDATION.md#022-종합-재검사)를 확인했다. [독립 사용 시험](CLI_VALIDATION.md#022-독립-사용-시험)에서 파일 검증과 과제 적격성을 구분하고, [검수 비용](SCALE.md#022-검수-비용)과 [재개 제한](BULK.md#022-재개와-거부-경계)을 따로 측정했다. 코드 검사 당시 미커밋·미추적 변경은 없었다. 로컬 QA 기록은 Git에서 제외했다.

- 판독의 **장별 대응**과 **여러 의뢰에 걸친 같은 사건의 시각**을 함께 확인한다. 접촉과 위험 기준 시각은 서로 다를 수 있다. `dataset fitness --version ID --details`의 `details.events`와 `details.windows`에서 시각 충돌과 순서 역전의 근거를 찾는다. 이전에 일반 관측 시간으로 사용한 구간도 확인한다. [검사 범위](FITNESS.md)를 참고한다.
- 제출·승인 때 주 영상, 참조 영상과 편집 계보의 파일을 다시 읽는다. 대용량 파일은 시간이 걸릴 수 있다. [근거 복구](RECOVERY.md) 후 다시 제출한다. 이미 승인된 주석은 자동 철회하지 않는다. [시각표](VIDEO.md)에 추정 경고가 있으면 편집본의 정상 PTS만으로 원본 촬영 시각을 확정하지 않는다.
- [배치 재개](BATCH.md) 전에는 원장과 영상 위치의 실제 변경 여부를 확인한다. GUI에서 아무것도 바꾸지 않고 닫는 경우 저장을 생략한다. 과거에 이미 바뀐 원장을 강제로 재개하지 않는다. [폴더 조사](CLI.md) 결과는 처리한 영상 수와 보호 폴더 제외 수를 구분한다.

0.2.1의 구현·테스트 기준은 `97f8ef9`다. [구판 반례와 회귀 검사](VALIDATION.md#021-연구-자료-재검사)와 [독립 사용 결과](CLI_VALIDATION.md#판독과-합성-후속-시험)를 확인한다. 실제 촬영에 적용할 때는 방향 코드의 의미, 공통 시계 교정과 노출 기준, 허용 시차, 외부 근거와 판독자 독립성을 별도로 검토한다.

## 수정할 때 먼저 볼 곳

| 영역 | 구현과 확인할 경계 |
|---|---|
| 파일과 원장 | [project.py](../src/visualreflex/project.py), [backup.py](../src/visualreflex/backup.py), [audit.py](../src/visualreflex/audit.py). 저장·재반입·중단 뒤 파일과 원장의 일치, GUI에서 프로젝트를 전환하는 동안의 잠금을 함께 확인한다. |
| 시간과 장 대응 | [media.py](../src/visualreflex/media.py), [timing.py](../src/visualreflex/timing.py), [capture.py](../src/visualreflex/capture.py). 순번과 원시 PTS, 표시용 보정, 측정한 시계 구간, 동기화를 분리한다. [탐색 검사](FULL_HD.md)에서 같은 코덱의 화소와 별도 디코더 차이를 확인한다. |
| 편집 | [series.py](../src/visualreflex/series.py), [edit.py](../src/visualreflex/edit.py), [render.py](../src/visualreflex/render.py). 고정 배경 길이와 클립 전체 배속을 구분한다. 저장 형태·실제 화소·부모 표본 대응과 [경계 검사](SERIES.md)를 함께 대조한다. |
| 승인과 판독 | [labels.py](../src/visualreflex/labels.py), [study_log.py](../src/visualreflex/study_log.py), [study.py](../src/visualreflex/study.py). 승인 수정본, 기계 제안, 사람의 판정, 조정·철회, 사용 신고를 구분한다. 이력과 이전 근거를 덮어쓰지 않는다. |
| 분할과 이력 | [dataset.py](../src/visualreflex/dataset.py), [split.py](../src/visualreflex/split.py), [exposure.py](../src/visualreflex/exposure.py), [footprint.py](../src/visualreflex/footprint.py), [releases.py](../src/visualreflex/releases.py). 입력, 관련 근거 영상, 이전 분할과 과거에 실제 사용한 자료는 범위가 다르다. |
| 연구 적합성 | [fitness.py](../src/visualreflex/fitness.py), [fitness_time.py](../src/visualreflex/fitness_time.py). 고정 시점의 입력과 현재 자격을 대조한다. 통계·보류 이유와 분할별 판정 근거를 GUI와 CLI가 공유한다. |
| 입력과 출력 | [exchange.py](../src/visualreflex/exchange.py), [streams.py](../src/visualreflex/streams.py), [stream_reader.py](../src/visualreflex/stream_reader.py). 사건표와 연속 입력을 분리한다. 입력만 받는 콜백에 앞으로의 장·정답·파일명·전체 길이를 전달하지 않는다. |
| 자동화 | [cli/main.py](../src/visualreflex/cli/main.py), [cli/batch.py](../src/visualreflex/cli/batch.py), [cli/batch_inputs.py](../src/visualreflex/cli/batch_inputs.py). 명령 추가 시 읽기·출력·변경 권한과 외부 입력을 먼저 정한다. 취소, 재개, 일부 성공과 오류 응답까지 시험하고 [스킬](../../.agents/skills/)의 예제도 대조한다. |

## 운영 중 발견한 문제와 대응

- 프로젝트의 모든 주석을 단건 조회마다 복원하던 병목을 [필요한 계보 조회](SCALE.md)로 좁혔다. 주변 주석 손상까지 알려면 `project verify`로 전체 검사를 한다.
- 경로와 인수만으로는 검사한 입력이 고정되지 않았다. 대상 목록·파일 내용과 필요한 빈 폴더까지 저장하고 재개 시 비교한다. 성공한 쓰기 직후 프로세스가 죽으면 응답이 없을 수 있다. [증거가 없는 쓰기를 반복하지 않는다](BATCH.md#실패와-재개).
- 원래 영상과 같은 파일을 가리키는 임시 하드 링크를 옮기면 관리 파일에도 영향을 줄 수 있다. [중단 복구](RECOVERY.md)는 해당 항목을 수동 확인 대상으로 둔다. 강제 종료는 격리된 자식 프로세스에서만 시험했다.
- 하나의 실제 촬영을 발췌했거나 여러 시점에서 찍었으면 촬영 ID·카메라·원래 순번·시계를 기록한다. 과거 판본의 로컬 연결과 외부 대조표에만 존재하는 연결까지 확인한다. 유사 후보를 자동 확정하지 않는다.
- 사람이 두 이름으로 제출하는 행동이나 외부 AI 사용을 프로그램이 식별할 수 없다. 별도 감독하에 [독립 판독](READING.md)을 실시한다. 불일치, 오래된 근거, 겹치는 관측 구간의 상충 판정을 조사하고 필요한 경우 다시 의뢰한다.

## 다음 연구를 시작하는 조건

1. [촬영 양식과 규약](STUDY.md)을 연구자와 합의한다. 보호 대상의 공간 범위, 접촉·위험·근접 판정, 개입과 미관측 처리, 시간 기준과 불확실성을 판본으로 남긴다.
2. 사건 이전과 이후, 사건 없는 일상 장면을 같은 수집 조건으로 확보한다. [촬영 시계](CAPTURE.md)와 독립 계측, 다중 카메라 대응·누락을 검증한다. 등록한 사용권과 실제 동의 범위를 확인한다.
3. 사람의 판독을 마치고 미결·변경 근거·판정 충돌과 분할 간 후보를 검토한다. [판본별 과제 검사](FITNESS.md)의 부족 사유를 확인한다. 임의로 표본 하한이나 위험 규칙을 추가하지 않는다.
4. 새 연구 코드는 이 앱의 바깥에서 관리한다. [연속 입력](STREAM.md)의 현재 장과 별도로 보관한 기준 정보를 연결하고 경보의 **실제 사용 가능 시점**을 측정한다. 실패·판단 불가도 기록한다. 실험 조건과 경보 집계 규칙은 시험 분할을 열기 전에 정한다.
5. 나중에 MCP나 실행 중인 앱 연동이 필요하면 우선 읽기 작업과 안정적인 ID, 상태·판본 지문을 재사용한다. 쓰기는 공통 잠금·상태 확인·검증 코드를 거치게 하고, 실시간 이벤트 전달과 권한 정책은 따로 설계한다. 현재 앱은 로컬 파일과 CLI를 통해 연동한다.
