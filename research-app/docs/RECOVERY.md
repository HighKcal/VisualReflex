# 작업 중단, 전체 백업과 복구

## 무엇을 보관할까

| 목적 | 내용 |
|---|---|
| 프로젝트 전체 백업 `.vrbackup` | 백업 시각까지 저장한 원장, 등록 영상 전체, 미작업·보관 자료, 촬영 시계, 주석 수정·승인 이력, 저장한 작업 상태와 모든 판본. 판본이 없어도 생성 가능 |
| 판본 보관본 `.vrset` | 특정 판본 고정 시점의 영상·원장·분할. [판본 복원](DATASETS.md)에 사용 |
| 연구용 출력 | 선별된 자료와 정답. 미작업과 수정 이력은 복원할 수 없음 |
| `project verify --out` | [지문 기준표](CLI.md#작업-전후-원본라벨-대조). 변경 추적과 대조에 사용 |

전체 백업과 판본 보관본은 **비공개**다. 원본과 식별 정보, 미공개 메모, 승인하지 않은 자료까지 들어갈 수 있다. 전체 백업은 암호화되지 않은 SQLite 사본을 포함하므로 신뢰하는 보관 위치만 쓴다. 연구용 출력이나 프레임 추출, 기존 백업 폴더 안에는 저장하지 않는다. 앱에 저장하지 않은 창의 변경, `.work`의 임시 파일, 임의로 넣은 미등록 파일, 외부 계측 원본은 별도다. 복구 가능성을 유지하려면 원본 외 다른 매체에도 사본과 목차 지문을 보관하고 주기적으로 새 경로에 시험 복원한다.

## 정상 상태에서 백업하기

Studio의 **프로젝트 → 프로젝트 전체 백업…**으로 새 폴더를 만든다. 시작 화면의 로컬 보관본 복원에서 폴더를 선택하면 새 프로젝트로 복원한다. 아래 예제는 `research-app`에서 실행한다.

```sh
mkdir -p ../artifacts
work=$(mktemp -d ../artifacts/recovery.XXXXXXXX)
p="$work/demo.vrstudio"
b="$work/before.vrbackup"
./scripts/vr -p "$p" project demo --apply
./scripts/vr -p "$p" --json project backup --out "$b" > "$work/receipt.json"
pin=$(./scripts/python -c 'import json,sys; print(json.load(sys.stdin)["result"]["manifest_sha256"])' < "$work/receipt.json")
./scripts/vr project backup-check "$b" --sha256 "$pin"
./scripts/vr -p "$work/copy.vrstudio" project restore "$b" --sha256 "$pin" --apply
./scripts/vr -p "$work/copy.vrstudio" project verify
```

전체 백업은 [SQLite의 온라인 백업](https://www.sqlite.org/backup.html)으로 WAL에 커밋된 변경까지 옮기고 등록 영상과 원장의 무결성·편집 재현을 확인한다. 백업 도중 원장이 달라지면 새 경로로 다시 시도한다. `backup-check`는 파일 구성과 SHA-256을 확인한다. `restore`는 새 위치에 복사해 독립적으로 디코드하고 편집, 판본과 주석 이력까지 검증한 뒤 게시한다. `--sha256`을 생략하면 폴더 내부의 목차를 신뢰한다. 지문은 처음 만든 사람이나 측정 내용이 올바름을 인증하지 않는다.

## 동시에 작업할 때

Studio에서 연 프로젝트는 한 창이 사용한다. `project status` 등 CLI 조회는 가능하다. CLI 변경이나 다른 창은 작업이 끝나고 **시작 화면으로** 돌아간 뒤 연다. 다른 프로세스에서 바뀐 결과가 감지되면 `state_changed`가 발생하므로 그 결과는 사용을 보류한다. 쓰기 작업에는 최신 `project.state`를 `--expect`로 넘길 수 있다. `busy`가 나오면 잠금 파일을 찾거나 지우지 말고 기존 창과 작업부터 확인한다. 프로세스가 끝나면 커널이 잠금을 해제한다.

로컬 Ubuntu 파일시스템의 협력적 디렉터리 잠금이다. 구버전, 직접 생성한 Python 호출이나 외부 SQLite 편집기는 잠금을 우회할 수 있다. 별도 쓰기 도구는 `with writer_lock(root):` 안에서 프로젝트를 열어 작업한다. 네트워크 드라이브에서의 잠금과 장치 장애 직후의 내구성은 보장하지 않는다.

## 비정상 종료 후

1. 모든 창과 작업을 종료하고 여유 공간·권한을 확인한다. 원본 디렉터리와 [SQLite 복구 로그](https://www.sqlite.org/lockingv3.html#hot_journals)를 함께 보존한다. `-journal`, `-wal`, `-shm`과 임시 폴더를 먼저 지우지 않는다.
2. `./scripts/vr -p "$p" --json project verify`로 검사한다. 읽기 전용으로 원장을 열지 못하거나 복구가 필요하면 `./scripts/vr -p "$work/rescued.vrstudio" project rescue "$p" --apply`로 **중지한 프로젝트**를 복구한다. 새 경로에만 DB와 복구 로그를 복사하고 SQLite에서 미커밋 변경을 처리한 뒤 등록된 영상과 함께 대조한다. 원래 프로젝트의 미등록·임시 파일은 그대로 남는다.
3. 등록 파일이 없으면 `video relink ID FILE --apply`로 같은 지문의 사본을 연결한다. 내용이 다르면 기존 파일을 별도 보존하고 정상 백업을 복원한다. 원장이나 근거가 손상된 상태에서 임의로 행을 편집하거나 기존 지문을 고치지 않는다.
4. `project remnants`는 `.work`의 임시 파일과 `media`의 미등록 파일을 보고한다. `items`를 하나씩 검토한다. `manual`에 있는 링크, 임의 이름 파일과 하위 폴더는 이동하지 않는다. 등록 직후 중단되면 임시 파일이 원본과 같은 파일을 가리킬 수 있다. 이런 항목도 `manual`에 남으므로 내용을 수정하지 않는다. 분리할 의사가 확인되면 `project quarantine --out NEW.vrquarantine --confirm HASH --apply`로 같은 파일시스템의 새 폴더에 옮긴다. `HASH`는 방금 받은 `confirmation`이다. 이동 전에 전체 무결성을 다시 검사한다. 명단은 이동 전에 남기므로 이동 중 취소했다면 두 위치를 대조하고 새 목록을 받는다. 이 작업은 원본 자료를 삭제하지 않는다.
5. 별도 내보내기 중단으로 출력 상위에 `.vrstage-*`가 남아 있을 수 있다. 진행 중인 프로세스가 없는지 확인하고 별도 보존한 뒤 새 경로로 다시 실행한다. 완성되지 않은 결과를 학습 입력으로 사용하지 않는다. 배치 회차가 불완전할 때는 [일괄 실행](CLI.md)의 지문과 실제 프로젝트의 ID·계보를 먼저 비교한다.
6. `project verify`로 다시 확인한다. 미등록·미검수·과거 판본과의 차이는 별도로 검토한다. 마지막으로 성공한 명령, 종료값, 상태와 목차 지문, 확인한 파일, 재실행 결과를 비공개 기록에 남긴다.
