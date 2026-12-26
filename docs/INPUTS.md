# 연구용 RGB 프레임 읽기

Studio의 **B → 고정 판본 · 내보내기 → 연구용 내보내기**에서 만든 폴더와 그 판본이 있는 `.vrstudio` 프로젝트가 필요하다. 원래 프로젝트나 같은 판본을 [로컬 보관본에서 복원한 프로젝트](DATASETS.md#4-고정하고-복원하기)를 지정한다. 사용권과 사건 연결의 최신 상태가 반영된 프로젝트를 사용한다.

저장소 루트에서 경로 두 개와 읽을 분할을 지정한다. 마지막 인수는 `train`, `val`, `test` 중 하나다.

```sh
project="$HOME/내 촬영.vrstudio"
research="$HOME/내 연구 자료"
.venv/bin/python -B scripts/read_samples.py "$project" "$research" --split train
```

프로젝트를 읽기 전용으로 열고 `dataset.json`의 ID와 지문을 프로젝트의 고정 판본과 대조한다. 다른 분할을 포함해 전체 출력의 PNG 화소, 파일 지문, 장별 시각, 사건표와 COCO를 검증한 뒤 현재의 사용권·승인·근거·분할 조건을 확인한다. 관리 원본 파일은 Studio의 **전체 무결성 검사**에서 별도로 대조할 수 있다. 사용이 보류된 판본과 변경된 출력은 오류로 끝난다. 검증을 통과하면 선택한 분할의 배열 형식과 읽은 장 수를 표시한다. 빈 분할은 0장으로 표시한다.

`Samples`는 순회를 시작할 때마다 사용 조건을 확인한다. 이미 열린 객체도 다음 RGB나 라벨을 반환하기 전에 로컬 SQLite 파일과 WAL의 크기·시각·식별자 변경을 확인한다. 바뀌었다면 판본 지문과 사용 조건을 다시 검사한다. 철회가 확인되면 순회를 중단한다. 이미 받은 배열·라벨과 다른 복제본의 철회까지 제어할 수 없다. 여러 프로젝트 사본에서 동시에 권리를 관리할 때는 최신 원장을 직접 확인한다. 연구용 폴더 전체를 다시 대조하려면 `Samples`를 새로 만든다.

## 픽셀과 정답 조회

아래 예제는 첫 표본을 확인한다. 전체를 순회할 때는 마지막 `break`를 뺀다. 연구 입력에는 `rgb` 배열만 전달한다. 사건 ID, 경로, 파일명, 시각, 판정, 주석과 촬영 정보는 별도의 관측 기록으로 다룬다.

```sh
.venv/bin/python -B - "$project" "$research" <<'PY'
from fractions import Fraction
from pathlib import Path
import sys

from scripts.read_samples import Samples
from visualreflex.project import Project

samples = Samples(Project(Path(sys.argv[1]), read_only=True), Path(sys.argv[2]), "train")
for rgb, frame in samples.frames():
    print(rgb.shape, rgb.dtype)
    display_time_s = Fraction(frame["display_time_s"])
    for event in samples.labels_for(frame["asset"], frame["ordinal"]):
        label = event["data"]
        observation = label["track"].get(str(frame["ordinal"]))
        print(display_time_s, label["outcome"], label["risk"], observation)
    break
PY
```

- `rgb`는 표시 방향을 적용한 `uint8` 배열이다. 모양은 `(높이, 너비, 3)`, 채널 순서는 빨강·초록·파랑이다. 픽셀은 한 장씩 해독한다. 크기를 통일하거나 정규화하지 않는다.
- 순회는 영상별 표시 순번 순이다. 영상이 바뀌거나 승인 구간 사이에 틈이 있으면 시간축도 끊긴다. `ordinal`은 0부터 센다. `display_time_s`와 `display_duration_s`는 해당 영상의 분수 초다. 원시 `pts`와 `duration_ticks`의 단위는 `time_base`를 곱해 초로 해석한다. `estimated_time`은 표시 시간 추정 여부다. `source_capture`의 나노초 범위는 기록이 있을 때 대응하는 원본 장과 그 촬영 시계에만 적용한다.
- 사건과 접촉 후보 구간은 `[start, stop)`이다. 겹치는 사건은 같은 RGB 한 장에 여러 승인 기록으로 조회된다. `track`의 점은 표시 픽셀 중심, 박스의 `xywh`는 표시 픽셀 가장자리 기준이다. `observation`이 `None`이면 그 장의 관측 기록이 없다. 승인된 `unknown`, 라벨 없음, 확정된 `clear`·`safe`를 구분한다. 구간 바깥의 표본과 누락된 관측은 자동 생성되지 않는다.

사건을 중심으로 골라 낸 클립은 구간의 시작·길이·끝만으로도 사건을 암시할 수 있다. 녹화 중의 연속 입력이나 조기 경보를 평가하려면 사건 이전부터 연속해서 확보한 입력, 입력 시각에 이용 가능했던 표본과 공통 시계로 대조한 근거가 필요하다. `future_dependency=true`인 변형과 사후 보간 관측의 시간 의존성을 확인한다. `physical_truth=invalid`인 합성본과 화면 좌표만으로 실제 접촉·이격 거리·회피 효과를 확인할 수 없다.

## 모의 연습과 실사 확인

[모의 연습](DEMO.md) 프로젝트를 먼저 만들면 Studio에서 같은 내보내기 메뉴를 확인할 수 있다. 터미널에서 판본 고정까지 마친 연습 프로젝트를 생성해 바로 내보내는 예제는 다음과 같다. `mktemp`는 연습 폴더의 상위 경로를 만든다.

```sh
demo_root=$(mktemp -d)
.venv/bin/python -B scripts/make_demo.py "$demo_root/연습.vrstudio"
PYTHONPATH=src .venv/bin/python -B - "$demo_root" <<'PY'
from pathlib import Path
import sys

from visualreflex.exchange import export_research
from visualreflex.project import Project
from visualreflex.releases import versions

root = Path(sys.argv[1])
project = Project(root / "연습.vrstudio", read_only=True)
export_research(project, versions(project)[0]["id"], root / "research")
PY
.venv/bin/python -B scripts/read_samples.py "$demo_root/연습.vrstudio" "$demo_root/research" --split train
```

연습 결과는 좌표·시각·화소의 대응과 자료 형식을 확인하는 데 쓴다. 실사에서는 별도로 촬영 시계와 판정 근거를 확인한다.

```sh
.venv/bin/python -B -m unittest discover -s tests -p test_read_samples.py -v
```
