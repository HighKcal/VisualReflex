# 검증 범위와 재현

**Studio 0.2.0**에서 영상·주석과 입력 자료가 의도한 방식으로 저장·검증되는지를 확인했다. 이 기록은 위험 탐지, 실제 회피 제어, 계측 장치의 정밀도나 사람 간 판독 일치도를 평가하지 않는다.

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
| 배포 코드 | `ede8da5`의 `20261226T143254.688325Z`에서 기존 487건과 추가 147건을 대조했다. 총 634건 통과, 건너뜀 0건, 283.789초. |
| 촬영 파일이 없는 사본 | [Theora 실사 검사 두 건](../tests/test_decode_edges.py)은 선택적으로 건너뛴다. `OK (skipped=2)`에서 건너뛴 두 건을 통과 수에 합산하지 않는다. |

별도 작업은 [CLI·GUI와 스킬 확인](CLI_VALIDATION.md), [프로젝트 규모·성능](SCALE.md), [대량 처리와 중단](BULK.md)을 참조한다. 검증할 커밋의 소스와 입력 지문을 고정하고 성능 비교는 다른 무거운 검사와 분리한다.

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
