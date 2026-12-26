# 검증 범위와 재현

**Studio 0.2.2**와 이전 판본에서 영상·주석과 입력 자료가 의도한 방식으로 저장·검증되는지를 확인했다. 이 기록은 위험 탐지, 실제 회피 제어, 계측 장치의 정밀도나 사람 간 판독 일치도를 평가하지 않는다.

## 새 작업 사본에서 확인하기

[설치](../README.md#환경-설정) 후 `research-app`에서 실행한다. 검사 스크립트는 영상을 내려받지 않는다. 결과·환경과 소스 사본은 저장소 루트의 `artifacts/qa/`에 기록한다. 새 검사마다 독립된 실행 폴더를 만든다.

```sh
./scripts/studio --version
./scripts/vr --json system info
./scripts/python scripts/check.py
```

`runs/<실행 ID>/run.json`에서 `exit=0`, `changed_during_test=false`, 커밋, Git 상태, 패키지 판본, `source_sha256`과 `source_modes`를 확인한다. `tests.log`의 총수와 건너뛴 항목을 함께 보고한다. `source.zip`은 실행 시점 소스·문서와 파일 모드를 포함한다. 개인 경로와 미커밋 소스가 포함될 수 있으므로 비공개로 둔다.

| 점검 지점 | 대상과 관측 |
|---|---|
| 0.1.0 인수 | 2026-12-26 UTC `20261226T121905.293049Z`에서 기존 487건 통과. 앱 분리 직후에도 별도 사본과 앱 전용 환경에서 같은 487건을 통과했다. |
| 0.2.0 통합 | `b3f8caf`의 `20261226T140524.970604Z`에서 631건 통과. 기존 487건의 시험 이름과 모듈이 모두 포함됐다. |
| 0.2.0 배포 코드 | `ede8da5`의 `20261226T143254.688325Z`에서 기존 487건과 추가 147건을 대조했다. 총 634건 통과, 건너뜀 0건, 283.789초. |
| 0.2.1 수정 코드 | `97f8ef9`의 `20261226T155947.412497Z`에서 `45a53f4`의 634건과 신규 26건을 대조했다. 660건 통과, 건너뜀 0건, 291.548초. |
| 0.2.2 수정 코드 | `75b83c1`의 `20261226T180145.646235Z`에서 `55593fd`의 기존 660건을 이름별로 대조하고 31건을 추가했다. **691건 통과**, 건너뜀 0건, 287.447초. |
| 촬영 파일이 없는 사본 | [Theora 실사 검사 두 건](../tests/test_decode_edges.py)은 선택적으로 건너뛴다. `OK (skipped=2)`에서 건너뛴 두 건을 통과 수에 합산하지 않는다. |

별도 작업은 [CLI·GUI와 스킬 확인](CLI_VALIDATION.md), [프로젝트 규모·성능](SCALE.md), [대량 처리와 중단](BULK.md)을 참조한다. 검증할 커밋의 소스와 입력 지문을 고정하고 성능 비교는 다른 무거운 검사와 분리한다.

## 0.2.2 종합 재검사

0.2.1 기준판과 수정판의 모의 프로젝트를 별도 폴더에서 검사했다. 동기화·판독 반례는 가상 시계와 시험용 판독 결과를 사용했다. [기존 자료 재검사 순서](HANDOFF.md#기존-자료-재검사)와 [독립 사용자 시험](CLI_VALIDATION.md#022-독립-사용-시험)을 함께 본다.

| 점검 | 재현한 문제 | 수정 후 확인 |
|---|---|---|
| [같은 사건의 복수 판독](../tests/test_reference_time.py) | 같은 시계의 접촉 후보가 각각 3 ms와 7 ms 근방이어도 넓은 기준 구간이 겹치면 통과했다. | 두 의뢰가 `conflict`로 보류됐다. 24장을 그대로 검증했고 양쪽 정답의 `decision`은 `null`이었다. 후보들이 1 ns라도 겹치는 대조군과 끝점만 닿는 경우를 구분했다. |
| [일반 관측 시간](../tests/test_fitness.py) | 같은 카메라의 다음 파일에서 시계가 되돌아가도 입력 권한, 미작업 여부와 비교 순서에 따라 일부 시간이 남았다. | 모순에 참여한 양쪽 모두를 분모에서 뺐다. 같은 카메라의 관련 근거가 손상돼 대조할 수 없을 때도 시간 산정을 보류했다. 순서를 바로잡은 대조군은 유지했다. |
| [검수 근거](../tests/test_labels.py) | 영상·참조 자료가 사라진 뒤에도 승인할 수 있었다. | 제출·승인 때 편집 계보와 참조까지 확인한다. 실패하거나 쓰기 도중 취소하면 이전 판본과 이력이 유지됐다. [비용 측정](SCALE.md#022-검수-비용)을 참조한다. |
| [경로 편집](../tests/test_motion_editor.py)과 [주석](../tests/test_annotation_ui.py) | 2번 장에서 누른 채 재생하다 9번에서 놓으면 다른 장이 수정됐다. 점만 고쳐도 보간 상자가 수동으로 표시됐다. | 재생·방향키·도구 전환 시 드래그를 취소했다. 출력 8장과 재현본을 대조했다. 한 장에 출처 하나만 기록하므로 변경하지 않은 관측의 보간·추적 근거를 유지했다. |
| [표시 시각](../tests/test_inspector.py) | PTS가 없는 원본에서 고정 FPS로 편집하면 시간 추정 경고가 사라졌다. | H.264 모의 원본 6장, 30 fps 편집본과 그 다음 편집본까지 추정 표시를 화면과 CSV로 확인했다. |
| [일괄 재개](../tests/test_view_state.py) | Studio에서 열고 닫거나 검수를 취소하면 내용이 같아도 재개가 막혔다. | 무변경 방문과 작은 쓰기 취소 뒤 성공한 단계는 재사용했다. 실제 승인이나 WAL 바이트 변경은 계속 차단했다. [복구 시험](BULK.md#022-재개와-거부-경계)을 참조한다. |
| [폴더 조사](../tests/test_cli_projects.py)와 [일괄 검사](../tests/test_cli_batch_inputs.py) | 관리 폴더 아래 파일이 조용히 빠져 전체 반입으로 해석할 수 있었다. | 제외 폴더 수와 표식을 안내한다. 경로를 직접 지정해 조사할 수 있어도 반입이 차단되는 파일을 구분했다. |

독립 검토자가 시계 순서를 전수 쌍 대조와 비교했다. 난수 시드 55593으로 만든 5,000개 조합에서 비교 대상 89,323쌍, 모순 48,912쌍이었다. 별도 구현으로 시드 84203의 4,000개 조합도 검사했다. 두 시험 모두 보류 대상의 차이가 없었다. 소프트웨어가 시계의 실제 교정 상태를 판정할 수는 없다.

`research-app`에서 다음 명령으로 위 주제와 관련된 182건을 다시 확인했다.

```sh
cd tests && QT_QPA_PLATFORM=offscreen ../scripts/python -W error -m unittest \
  test_reference_time test_fitness test_view_state test_study_ui test_labels \
  test_motion_editor test_annotation_ui test_inspector test_cli_projects test_cli_batch_inputs
```

### 실사 자료와 원본 보존

- 기존 공개 촬영본을 사용한 `tracking-ui/20261226T180225.859064Z`에서 보호 영역 14,676,480화소를 대조했다. `throw-motion/20261226T180225.314046Z`에서 6경로 × 26장을 검사했다. 고정 길이에서 물체만 2배속일 때 마지막 13장은 경로 종료 뒤의 배경이다. 이 결과에서 실제 속도와 접촉을 추론하지 않는다.
- [Full HD 대조](FULL_HD.md) `full-hd/20261226T180301.798324Z`에서 VP8 원본 520장의 PTS는 두 디코더가 일치했다. RGB 채널 절대차의 평균은 1.402, 최대는 10이었다. 장 길이는 42,000,000 ns와 41,708,333 ns로 달랐다. 같은 앱의 편집 재현본은 파일 지문이 같았고 읽기 취소 후 재탐색과 렌더 취소 시 원상 복구를 확인했다.
- 실행 ID는 로컬 `artifacts/qa/` 기준이다. `review-55593fd/`에 비교 로그와 파일 목록을 따로 보관했다. 원본·실습·인수인계 자료 299개(326,450,482바이트)의 크기, 수정 시각과 SHA-256을 대조했다. 로컬 영상·시험 원장·실행 로그는 공개하지 않는다.

## 0.2.1 연구 자료 재검사

기준은 `45a53f4`, 동작과 테스트를 대조한 수정본은 `97f8ef9`다. 구판의 별도 사본과 **모의 영상·가상 시계·시험용 판독**으로 반례를 만들었다. 실사 판정 경로를 시험할 때만 격리한 프로젝트에 촬영 속성을 부여했다. 아래 순번은 0부터 센다.

| 문제 | 0.2.0에서 재현 | 0.2.1 결과 |
|---|---|---|
| [방향 원문과 집계](../tests/test_fitness.py) | 두 답이 같은 `판정 불가`, `판독 불가`, `측정 불가`, `미측정`, `불확실`이 각 1건으로 집계돼 방향 과제가 통과했다. | 방향 5→0건, `missing_direction` 5건. 원문, 판독 일치와 별도 근거가 있는 접촉·위험은 유지됐다. [규약 검사](../tests/test_study.py)는 사용자 코드, 부호·문자 변형, 중복·결측, 옛 판정 충돌도 확인한다. |
| [같은 시계의 두 카메라](../tests/test_reference_time.py) | 의뢰 `[0,10)` 안에서 주·참조 7번이 각각 700 ms와 1,000 ms에 시작했다. 전체 범위가 겹쳐 조기 경보와 방향이 모두 통과했다. | 표시상 대응한 10쌍 중 7·8·9에서 약 300 ms 차이를 검출했다. 접촉과 위험 기준 `[7,9)`에 각각 2쌍이 포함됐다. 판독 일치는 유지하고 두 과제를 보류했다. 허용값·미계측·일반 구간·별도 기준 시각도 검사한다. |
| [물체 분리용 정렬](../tests/test_cli_edit.py) | 물체 1/2배속, 간격 2에서 출력 5가 배경 10과 물체 5를 썼다. 물체 5의 정렬 실패가 요약에서 빠졌다. | [등간격 입력](../tests/test_series.py)은 1장, 별도 가변 간격 입력은 같은 물체를 쓴 출력 5·6 두 장이 분리 보류였다. 복원은 0장이다. 두 역할이 겹친 출력 장은 총계에 한 번만 센다. |

수정본에서 구판의 두 모의 고정판과 보관본 복원 결과를 비교했다. 평가에 쓰는 정답이 달라진 연속 출력은 `truth.json`에서 검사 실패로 구분했다. 새 경로로 재출력한 알고리즘 입력은 구판과 바이트가 같았고 원장과 복원본에서 생성한 새 출력 전체도 같았다. 별도 시간 대조 6건 중 영향 없는 사건과 일반 구간 2건은 구판 출력 지문까지 유지됐다. [자료 보존과 재발행](HANDOFF.md#기존-자료-재검사)을 따른다.

- 독립 대조 스크립트에서 시각 경계·한도 조합 11,907개, 가변 간격 모의 영상에 적용한 동기화 설정 400개에서 4,485쌍, 합성 44조건의 실제 제거·분리 호출 352장을 비교했다. 판정이나 집계 차이는 없었다. 구판 16장 합성본의 RGB·표시 시각·부모 순번·편집 조건도 일치했다.
- 로컬 추가 검사에서 공개 투구 영상으로 `scripts/check_motion_real.py`의 6경로 × 26장과 [GUI·CLI 통합 검사](CLI_VALIDATION.md#판독과-합성-후속-시험)를 확인했다. 접촉·위험·방향의 실측 정답과 별도 카메라 시계는 없는 자료다.
- UTC 기준 보존 위치는 `artifacts/qa/quality-45a53f4/`, `artifacts/qa/throw-motion/20261226T160017.570314Z/`다. 원본·실습·인수인계 299개 파일의 크기·수정 시각·내용 지문을 대조했다. 개인 경로, 영상과 실행 산출물은 공개하지 않는다.

관련 회귀 검사 16건을 빠르게 확인하려면 `research-app`에서 다음 명령을 실행한다.

```sh
cd tests
QT_QPA_PLATFORM=offscreen ../scripts/python -W error -m unittest -v \
  test_study.StudyTests.test_unspecified_direction_is_never_inferred_from_prose_or_the_axes_description \
  test_fitness.FitnessTests.test_recheck_free_text_on_plan_release_and_restore_without_changing_the_ledger \
  test_reference_time \
  test_series.PresetTest.test_plate_rejections_follow_both_sample_clocks_once_per_output \
  test_cli_edit.EditTests.test_missed_plate_on_skipped_source_still_flags_the_retimed_cutout
```

## 핵심 동작과 실패 경로

| 확인 사항 | 검증 근거와 판정 |
|---|---|
| 표시 장과 시간 | [디코딩](../tests/test_media.py)과 [시간 연산](../src/visualreflex/timing.py)에서 표시 순번, 타임베이스, B 프레임, 가변 간격, 중복·누락·역행, 화면 방향을 대조한다. 실제 센서 시각이 없으면 표시 시간으로 대체하지 않는다. |
| 영상 변형 | [배속·샘플 대응](SERIES.md), [실사 합성](MOTION.md), [추적 창](TRACKING_UI.md)에서 물체 표본과 출력 길이, 보호 영역·화면 경계와 재현을 확인한다. 숫자만으로 가림·형상·잔상과 자연스러움을 판정하지 않는다. |
| 판독과 시간 근거 | [조사 원장](../tests/test_study.py)과 [판독 창](../tests/test_study_ui.py)에서 미작업·판단 불가·확인된 비위험, 비접촉 위험, 두 판독자와 제3자, 시간 구간 충돌·철회·오래된 근거를 시험한다. 신원과 측정의 진위는 확인할 수 없다. |
| 입력과 분할 | [판본](../tests/test_releases.py), [분할 노출](../tests/test_exposure.py), [연속 입력](../tests/test_stream.py), [연구 조건](../tests/test_fitness.py)에서 참조·파생·다른 프로젝트의 과거 노출, 겹치는 관측과 사용 이력, 원본과의 불일치와 미등록 구간을 확인한다. |
| 대량 자동화 | [목록](../tests/test_cli_batch.py) 256단계와 [외부 입력](../tests/test_cli_batch_inputs.py)에서 변경·추가·누락·부분 반입·기존 폴더 충돌·취소·등록 직후 응답 전 종료를 시험한다. 일부 성공한 쓰기는 자동 원복되지 않는다. |
| 복구와 보호 | [백업](../tests/test_backup.py)과 [비정상 종료](../tests/test_recovery.py)에서 관리 사본 복사·인코딩·등록·커밋 직후 격리 자식에 SIGKILL을 보냈다. SQLite 저널·WAL 복구와 미등록 파일 격리, ENOSPC 오류 주입과 SQLite 용량 제한도 확인했다. 실제 전원 단절·디스크 고장·공유 드라이브는 시험하지 않았다. |

## 실사와 모의 자료에서 직접 확인한 범위

- `ede8da5`의 Qt 가상 화면에서 세 촬영 파일을 사용해 영상 11편·1,223장, 주석 11건·수정 이력 19건을 확인했다. 연구용 출력 62장·주석 4건·박스 52건과 CSV·JSONL, COCO 재반입을 대조했다. 별도 변형 12조건에서 234장을 생성했다. 실사 접촉과 위험은 모두 판단 불가로 유지했다. `workflow-20261226T143548Z`와 `cli/workflow/20261226T143548.923596Z`의 결과다.
- 실사 투척의 같은 26장에서 경로 6개를 확인했다. [물체만 배속하거나 클립 길이도 바꾼 결과](SERIES.md#배속-적용-범위-선택)가 달랐다. 실제 충돌이나 물리적 속도는 측정하지 않았다.
- 모의 자료는 [사건별 159장](DEMO.md)과 [연속 524장](STUDY_DEMO.md)을 구분했다. 판본의 구성·분할과 검증 경로를 연습할 수 있다. 분할별 표본 수가 작고 장면과 운동이 반복되므로 실제 환경의 성능을 추론할 수 없다.

## 선택적 실사 자료

저장소에는 영상을 포함하지 않는다. 출처·사용 조건을 확인하고 허용된 원본만 파일명 그대로 저장소 루트의 `data/real/`에 준비한다. 지문이 다르면 같은 검증으로 보고하지 않는다. 표시 시각은 촬영 시계와 다를 수 있다. 실제 거리, 접촉, 위험이나 회피 효과를 입증하는 표본이 아니다.

| 원본과 출처 | 로컬 SHA-256 | 확인 사항 |
|---|---|---|
| [Skyballslowmotion.ogv](https://commons.wikimedia.org/wiki/File:Skyballslowmotion.ogv) · Bcjordan, 2009 · [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) | `73c210bb297affc19cbf7c050c20069765198d86758dca24897eb9a3b5453d69` | 224×64, Theora, 77장, 원시 PTS −1~75, 시간값 있는 빈 패킷 1개 |
| [Throwing-slowmotion-man2013.ogv](https://commons.wikimedia.org/wiki/File:Throwing-slowmotion-man2013.ogv) · Nesnad, 2013 · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | `36407d7edaa0c2b8fc8c1072a033674a8a5d71aad636c60f9b6c07b433abf89d` | 420×340, Theora, 418장, 1/30초 간격, 원시 PTS 0~417 |
| [Bobcat (Lynx rufus)](https://commons.wikimedia.org/wiki/File:Bobcat_(Lynx_rufus).webm) · USFWS/NCTC, 2014 | `9ba87be0eed5ac0b97cb31a222734919526e2ea4c78669939f57000490718390` | 1920×1080, VP8, 520장, [독립 디코드와 실사 처리 시간](FULL_HD.md) |

실사 투척 원본에는 `./scripts/python scripts/check_motion_real.py`로 [물체 분리와 배경](MOTION.md)을 확인한다. [추적 화면](TRACKING_UI.md), [시간표와 경로 캐시](TRACK_PERFORMANCE.md), [CLI 검증](CLI_VALIDATION.md)도 참고한다.

세 자료의 지문이 맞으면 다음과 같이 GUI의 실사 과정을 다시 실행할 수 있다. [검사 코드](../scripts/check_workflow_real.py)는 실제 화면에서 대화상자 입력을 자동화한다. 검수자 이름과 승인은 절차를 시험하기 위한 값이다.

```sh
xvfb-run --auto-servernum --server-args="-screen 0 1920x1080x24 -nolisten tcp" \
  env QT_QPA_PLATFORM=xcb ./scripts/python -W error scripts/check_workflow_real.py
```

`workflow-<실행 ID>/run.json`의 `verified_project`, `research`, `variations`, `contacts_measured`를 확인한다. 초당 표시 수, 센서의 실제 획득 시각과 알고리즘의 판단 지연은 별개다.
