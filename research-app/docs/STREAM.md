# 원본 전체를 한 장씩 읽기

조기 경보 연구에서 사건 구간의 시작과 길이가 정답의 단서가 될 수 있다. **연속 입력 · 원본 전체** 과제는 승인 주석이 없는 영상도 포함하고, 허용된 각 원본의 첫 표시 장부터 마지막 장까지 한 번씩 저장한다. 앞뒤 일상 장면과 주석 사이의 빈 구간도 유지한다. **미작업, 판단 불가, 확인된 비위험은 서로 다르다.** 관측·접촉·위험·박스 과제의 [승인 구간 내보내기](INPUTS.md)는 별도 기능이다.

- 활성 상태이고 입력용으로 등록된 원본이 대상이다. 참조용·보관함·출처 미지정·사용권 검토 대기는 제외한다. 로컬 전용은 `--local`로 포함한다. 모의 원본도 기본으로 허용하므로 실사만 다룰 때는 `--no-simulations`를 쓴다.
- 편집·배속·합성 영상과 그 후손은 입력에서 제외한다. 외부에서 미리 잘랐거나 다시 인코딩한 영상은 파일만으로 판별할 수 없다. 원본의 시작·종료 시점과 수집 기준 자체가 사건에 맞춰져 있는지 확인한다.
- 계획의 경고와 내보내기·검증 응답의 `availability`를 확인한다. `causal`은 연구자의 진술이다. `future`는 미래 정보를 사용했고 `unknown`과 `unregistered`는 근거나 촬영 카드가 부족하다. 이런 영상도 순방향으로 재생할 수 있으나 인과적 평가의 입력으로 확정하지 않는다.
- 같은 촬영 세션과 과거에 노출한 자료의 연결은 [분할 규칙](SPLIT.md)을 따른다. 판본을 고정하면 주석이 없던 입력의 묶음도 이후 분할에 영향을 준다. 한 영상의 끝과 다음 영상의 시작을 이어 붙이지 않는다.

## 내보내고 대조하기

Studio의 **B → 분할 · 누수 검사**에서 **연속 입력 · 원본 전체**를 선택하고 포함 영상과 고정 배정을 검토한 뒤 판본을 고정한다. **고정 판본 · 내보내기**에서 이 판본을 골라 **연속 입력 내보내기** 또는 **연속 입력 검증**을 실행한다. 새 폴더 전체에 비공개 근거가 들어간다. [로컬 보관본](DATASETS.md)으로 원본과 이력도 별도 보존한다.

터미널 예제는 `research-app` 폴더에서 실행한다. 새 모의 프로젝트로 연습하는 절차다. 실제 프로젝트에서는 `project demo`를 생략하고 최신 사용권과 [계획·분할 검사](CLI_DATASET.md)를 확인한 뒤 고정한다.

```sh
mkdir -p ../artifacts
work=$(mktemp -d ../artifacts/stream-XXXXXXXX)
p="$work/연습.vrstudio"
out="$work/연속.vrstream"
./scripts/vr -p "$p" project demo --apply
./scripts/vr -p "$p" dataset plan --task stream --out "$work/plan.json"
./scripts/vr -p "$p" dataset check "$work/plan.json"
./scripts/vr -p "$p" dataset freeze "$work/plan.json" --name '연속 01' --apply
./scripts/vr -p "$p" --json stream export '연속 01' --out "$out" > "$work/export.json"
pin=$(./scripts/python -c 'import json,sys; print(json.load(sys.stdin)["result"]["manifest_sha256"])' < "$work/export.json")
./scripts/vr -p "$p" stream verify '연속 01' "$out" --sha256 "$pin"
./scripts/python scripts/read_stream.py "$out" --split train --sha256 "$pin"
```

모의 연습에서는 원본 4편 153장과 승인 주석 3건을 내보냈다. 학습 90장, 검증 27장, 시험 36장이다. 각 명령의 성공을 확인하고 다음으로 넘어간다. `stream export`는 원본·근거 파일 지문, 고정 판본과 현재 사용 조건을 확인한다. 저장한 모든 장을 다시 풀어 원본 표시 화소와 대조하고 시각·검수 자료까지 확인한 뒤 지정한 새 폴더로 옮긴다. 대조 도중에 취소하거나 실패하면 완성 폴더를 남기지 않는다.

**처음 얻은 `manifest_sha256`을 자료와 따로 신뢰할 수 있는 곳에 보관한다.** 파일만 다시 해시하면 원래와 같은지 알 수 없다. 사용할 때마다 최신 프로젝트에서 전체 분할을 `stream verify`로 검사한다. `--sha256`을 생략하면 지금의 원본·판본·파일 정합성과 사용 자격만 확인한다. 별도 지문을 제공하면 저장 당시의 바이트까지 대조한다. 검증 성공으로 외부 공유 권한이 생기지는 않는다. 판독 보류 규칙이 강화되면 같은 과거 판본도 재검사 시 판정 보류로 바뀔 수 있고 비공개 자료와 목차 지문이 달라질 수 있다. 원래 앱 버전과 외부 기준 지문을 보존하고, 차이가 있으면 이유를 검토한 후 새 판본으로 작업한다.

## 알고리즘에 전달하는 값

[독립 판독 모듈](../src/visualreflex/stream_reader.py)은 Python 표준 라이브러리와 NumPy만 사용한다. [실행 예제](../scripts/read_stream.py)의 `begin`을 영상마다 초기화할 신뢰된 함수로 바꿔 쓸 수 있다. 모듈 파일만 다른 실행 환경에 둔 경우 `from stream_reader import replay`로 가져온다.

```python
from visualreflex.stream_reader import replay

def begin():
    previous = None

    def consume(frame):
        nonlocal previous
        now = frame.elapsed_pts_s
        if now is not None and previous is not None:
            print(frame.ordinal, now - previous, frame.rgb.shape)
        previous = now

    return consume

count = replay(folder, "train", pin, begin)
```

`folder`는 연속 입력 폴더이고 `pin`은 보관한 64자리 소문자 지문이다. 판독기는 목차와 선택 분할의 입력 파일 지문을 모두 확인한 후 각 영상마다 `begin()`을 호출한다. 반환한 함수가 현재 장을 처리하고 돌아온 뒤 다음 장을 푼다. 입력이 빈 분할에서는 0을 반환한다. 예외로 중단된 실행의 결과는 완전한 순회로 집계하지 않는다.

| 매번 전달하는 필드 | 의미 |
|---|---|
| `rgb` | 표시 방향의 읽기 전용 NumPy `uint8` 배열. 모양은 `(height, width, 3)`, 채널 순서는 R, G, B다. 크기 조정이나 화면 주석이 없다. |
| `ordinal` | 영상마다 0에서 시작하는 표시 순번. 디코드한 장마다 1씩 증가한다. |
| `elapsed_pts_s` | 현재 원시 PTS에서 첫 장 PTS를 뺀 뒤 시간 단위를 곱한 초 단위 `Fraction`. 계산에 쓸 수 없으면 `None`이다. |
| `pts_status` | 아래 표의 현재 장 상태다. |

| 상태 | 판별 기준 |
|---|---|
| `observed` | 첫 PTS가 있으며 현재 PTS가 앞서 읽은 최댓값보다 크다. 첫 장은 음수 PTS도 가능하고 경과 시간은 0이다. |
| `missing` | 현재 PTS가 없다. |
| `duplicate`, `regression` | 현재 PTS가 앞서 읽은 최댓값과 같거나 그보다 작다. |
| `no_origin` | 첫 PTS가 누락된 영상에서 새로 증가한 PTS가 관측됐다. 첫 장 기준 경과 시간은 끝까지 비워 둔다. |

`observed`에서만 경과 시간을 전달한다. 미리보기 시각 보간, 다음 장 시각, 마지막 길이, 평균 프레임률은 이 계산에 쓰지 않는다. 가변 간격과 큰 시각 차이는 그대로 남는다. PTS 이상이 있더라도 RGB는 표시 순서대로 모두 전달한다. 표시 간격만으로 촬영 누락, 실제 경과 시간이나 중간 편집 여부를 결정할 수 없다.

모델에 주는 값은 위 네 필드로 제한한다. 전체 장수, 마지막 장 여부, 파일명, 영상 ID, 분할, 지문, 촬영 시계와 정답은 전달하지 않는다. **판독기와 모델의 실행 권한을 구분한다.** 이 예제의 함수 호출은 신뢰한 코드끼리의 전달 규약이다. 같은 프로세스에서 파일 접근이나 임의 코드 실행을 차단해 주지는 않는다. 별도 평가에서는 실행 담당자가 판독기를 소유하고, 모델에는 폴더·목차 접근 권한 없이 현재 장만 전달한다. 당시의 예측과 실패를 확정한 뒤 다음 장으로 넘어간다. 예측 기록과 비공개 자료의 대조는 사후에 수행한다.

## 파일 형식 `visualreflex.stream/1`

```text
연속.vrstream/
  manifest.json
  inputs/{train,val,test}/{key}/
    time.jsonl
    rgb.bin
  private/{key}/
    source.json
    timeline.jsonl
    truth.json
```

- `manifest.json`은 실행 담당자용이다. `format`, 판본 지문 `snapshot_sha256`, 비공개 자료 전체 지문 `private_sha256`, `streams` 목록을 담는다. 영상별로 `key`(32자리 소문자 16진수), `split`, 양의 정수 `width`, `height`, `frames`와 `files`가 있다. `files`는 두 입력 파일명에서 각 파일 바이트의 SHA-256으로 연결된다. `key`는 판본과 원본 ID에서 정해지며 원본 이름과 사건 정보를 넣지 않는다. 목차는 64 MiB까지, 영상 한 장은 4천만 픽셀까지 지원한다.
- `time.jsonl`은 한 장에 한 행이며 필드는 `ordinal`, `elapsed_pts_s`, `pts_status`다. 시간은 `"0"`, `"1001/30000"` 같은 정확한 초 단위 문자열 또는 JSON `null`이다. 한 줄은 줄바꿈까지 최대 512바이트다.
- `rgb.bin`은 같은 순서로 블록을 연이어 저장한다. 블록마다 먼저 **4바이트 부호 없는 빅엔디언 정수**로 뒤따르는 압축 바이트 수를 쓴다. 그 길이만큼 읽어 독립된 zlib 스트림 하나를 풀면 RGB24가 왼쪽 위부터 행 순서로 나온다. 패딩 없이 `N = 3 × width × height`바이트다. 압축 길이는 양수이며 `N + floor(N / 100) + 64` 이하다. 끝이 잘리거나 풀린 크기가 다르거나 여분의 바이트가 있으면 거부한다.
- 비공개 `source.json`에는 판본과 원본 ID·출처·스트림·묶음·지문, `time_base`, 표시 픽셀 종횡비 `sar`, 코덱·B 프레임 여부·보고 장수·빈 패킷·경고와 [촬영 시계](CAPTURE.md)가 있다. `capture=null`이면 시계표가 없다. 표가 있으면 장별 `measured`의 정수 ns 하한·상한과 `missing`·`unknown`을 구별한다.
- 비공개 `timeline.jsonl`에는 표시 순번별 원시 `pts`, `duration_ticks`, [미리보기용 시각](VIDEO.md) `display_time_s`, 표시 길이 `display_duration_s`, 추정 여부 `estimated_time`이 있다. 원시 값은 음수·중복·역행·누락까지 보존한다. 미리보기의 추정과 표시 길이 계산에는 미래 장이 쓰일 수 있다.
- 비공개 `truth.json`에는 판본을 고정할 때의 조사 자료 `source`, 승인 사건 `events`, 검토 구간 `windows`와 미표시 상태 `unmarked`가 있다. 같은 영상에서 여러 사건이 겹쳐도 입력 장수는 변하지 않는다. 구간은 표시 순번 `[start, stop)`이다. 원본별 검수 근거를 [판본에서 구성하는 코드](../src/visualreflex/study.py)를 참조한다. `decision.physical_direction`은 [인정된 표기](STUDY.md#실공간-방향을-기록할-때)가 아니면 빈 문자열로 내보낸다. 자유 입력 원문은 원장의 판독 이력에서 확인한다. 두 사람이 일치하거나 조정이 끝나도 [촬영 시각 보류](FITNESS.md#복수-시점-근거의-시간-보류)가 있으면 해당 사건·관측의 `decision`은 `null`이며 `reference_time_status`와 `reasons`를 남긴다. 바깥쪽 승인 주석을 대체 정답으로 쓰지 않는다.

JSON은 UTF-8로 키를 정렬하고 불필요한 공백을 생략하며 각 객체 뒤에 LF를 둔다. 목차 파일 지문은 마지막 LF를 포함한다. 비공개 지문은 영상별로 세 비공개 파일의 **파일명 → SHA-256** 객체를 만든 뒤 `key`별로 묶어, [공용 직렬화](../src/visualreflex/project.py)의 `dumps`로 쓴 UTF-8 바이트에 SHA-256을 적용한다. 이 계산용 객체 끝에는 LF를 붙이지 않는다. 영상별 정답 지문을 목차에 공개하면 빈 주석을 식별할 수 있어 전체 지문만 싣는다.

독립 판독은 목차와 선택 분할의 `inputs`만 필요하다. 선택 분할과 목차는 읽기 전후 다시 대조한다. 중간 오류나 취소 때는 앞서 전달받은 장으로 만든 해당 실행의 결과도 폐기한다. 다른 분할·비공개 파일, 원본과 권리 철회는 독립적으로 확인하지 못한다. 파일을 전달한 뒤 변경된 사용 조건은 최신 원장에서 다시 확인한다. 판독 시 추가 메모리는 목차·파일 목록과 장별 압축·해제 버퍼에 사용한다. Studio에서는 별도로 고정 판본과 영상 색인을 읽는다.

## 연구에서 해석할 수 있는 범위

순방향 전달은 **기록 영상의 표시 순서**를 기준으로 한다. B 프레임이 있는 원본의 해독은 나중에 표시될 장을 먼저 참조할 수 있다. 파일의 PTS와 센서 노출·호스트 도착·판단 완료 시계는 다르다. 이 예제는 실시간 속도에 맞춰 대기하거나 경보 선행 시간과 미탐률을 계산하지 않는다. 측정하려면 촬영 연속성, 공통 시계와 오차, 유효한 사건·평가 구간 및 경보 기준을 별도로 검수해야 한다.

[검사 코드](../tests/test_stream.py)는 VFR·누락 PTS, 미작업·여러 분할, 촬영 기록과 판본 복원, 순방향 전달, 변조·취소·사용권 변경을 확인한다.

```sh
./scripts/python -W error -m unittest discover -s tests -p test_stream.py -v
```
