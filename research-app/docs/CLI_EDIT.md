# 터미널에서 편집 조건 비교하기

[CLI 안내](CLI.md)와 같은 프로젝트를 사용한다. `edit plan`으로 검사하고, `edit preview`로 출력 장을 대조한 뒤, `edit render --apply`로 프로젝트에 새 영상을 등록한다. **편집본의 움직임은 화면상의 합성이다.** 실제 접촉·위험·충돌 시각·회피 방향의 정답을 만들지 않는다. 물체를 제거한 영상도 실제 비위험 사례로 확정할 수 없다.

## 공개 촬영본으로 시작하기

[출처와 지문](VALIDATION.md)을 확인하고 허용된 투척 원본을 `data/real`에 준비한다. 저장소 루트에서 새 프로젝트를 만든다. 다른 프로젝트에서는 `P`, `V`, 구간과 박스를 바꾼다. ID는 전체 또는 고유한 앞 6자리 이상을 쓸 수 있다. 출력 파일은 프로젝트 밖의 새 경로여야 한다.

```sh
mkdir -p artifacts/qa
R=$(mktemp -d "$PWD/artifacts/qa/edit-example.XXXXXX")
P="$R/실사 사본.vrstudio"
V=Throwing-slowmotion-man2013.ogv
./scripts/vr -p "$P" project create --name 투척 --apply
./scripts/vr -p "$P" video import "data/real/$V" --origin recording --apply
./scripts/vr edit options
```

화면의 276~301번 장은 CLI에서 `--start 275 --stop 301`이다. 순번은 0부터 시작하고 끝은 제외한다. 직접 구간 대신 `--mark '구간 이름'`을 쓸 수 있다. 둘 다 생략하면 전체 영상이다.

### 밝기와 잡음만 다르게 만들기

```sh
./scripts/vr -p "$P" --json edit plan "$V" --start 275 --stop 301 \
  --brightness=-20,20 --noise 0,6 --seed 7,9 --out "$R/light.json"
./scripts/vr -p "$P" --json edit preview "$V" --queue "$R/light.json" \
  --item 1 --at 7 --out "$R/light.png"
./scripts/vr -p "$P" --json edit render "$V" --queue "$R/light.json" --apply
```

기본 `--combine`은 모든 값을 교차한다. 잡음이 0일 때 시드만 다른 중복은 한 번 남긴다. 밝기 2가지 × 잡음 조건 3가지로 6편이다. `--one-factor --baseline --brightness=-20,20 --noise 6`이면 공통 조건, 어둡게, 밝게, 잡음만 넣은 4편이다. 무잡음 원본에 `--one-factor --brightness=-18,18 --noise 5 --seed 11`을 쓰면 어둡게, 밝게, 잡음 σ 5 총 3편이다. 시드 11은 잡음에만 적용한다. 여러 시드는 `--combine`으로 교차한다. 기준 편집에 이미 잡음이 있으면 한 항목씩 바꿀 때 시드도 별도 변화 조건이다.

`edit plan`의 `count`, `frames`, `rgb_bytes`는 목록 전체의 편수, 장수와 압축 전 RGB 바이트 수다. 실제 디스크 공간은 다르다. `items`에서 각 조건의 `item`, `look`, `duration_s`, `frames`, `existing_id`를 확인한다. `--details`를 붙이면 전체 관측 키·마스크·배경 이동값과 편집 판본도 반환한다. `--out`을 빼면 파일을 쓰지 않는다.

### 한 물체의 경로와 물체 배속 바꾸기

첫 장의 물체 둘레를 지정해 색 추적을 제안받는다. `track.json`의 박스를 원본과 먼저 대조한다. 화면의 비슷한 색이나 가림 때문에 다른 물체로 넘어가면 구간을 나누거나 키를 직접 지정한다. 추적 제안은 승인 주석으로 등록되지 않는다.

```sh
./scripts/vr -p "$P" --json frame track "$V" --start 275 --stop 301 \
  --box 199.5,129,18,14 --method color --out "$R/track.json"
./scripts/vr -p "$P" --json edit plan "$V" --start 275 --stop 301 \
  --motion "$R/track.json" --paths front,left,right,miss_left,miss_right,restore,remove \
  --tempos 1/2,1,2 --out "$R/paths.json"
./scripts/vr -p "$P" --json edit preview "$V" --queue "$R/paths.json" \
  --item 5 --at 7 --out "$R/path.png"
./scripts/vr -p "$P" --json --progress edit render "$V" --queue "$R/paths.json" --apply
```

- `front,left,right`는 정면·왼쪽·오른쪽 접근, `miss_left,miss_right`는 좌우로 빗나감이다. `--center-y 35`는 이 다섯 경로의 중심을 원본 높이의 35%에 둔다. 좌우 반전은 경로 합성 뒤에 적용한다.
- `copy`는 관측 궤적을 따르고 `shift_left,shift_right`는 원본 폭의 15%만큼 옮긴다. `current`는 수동 목표 키를 쓴다. `restore`는 원위치 재합성, `remove`는 제거만 수행한다. 기본 적용 범위에서는 배속과 무관하게 각각 한 편이므로 위 목록은 5 × 3 + 2 = 17편이다.
- `--tempos`의 기본 범위는 `--tempo-scope object`다. 물체만 바꿔 배경 구간을 유지한다. 물체 시각이 끝에 도달하면 이후 장에는 배경만 남고 느리면 경로 끝이 잘릴 수 있다. `--speed`는 합성 후 영상 전체의 표시 배속이다. 실제 물체의 m/s로 해석하지 않는다.
- `--item`은 조건 순번이며 `--at`은 **출력 장의 순번**이다. 위 5번 조건의 7번 장은 배경 입력 `source_ordinal=282`, 물체 입력 `object_ordinal=289`를 사용한다. 미리보기 PNG는 글자 없는 검토용 RGB다. JSON에 영상 ID와 지문, 원본 표시 시각, 가림 전 목표 박스, PNG 지문이 나온다.
- 한 편에서 분리하는 물체는 하나다. 같은 입력에서 물체별로 다른 결과를 만들거나, 생성한 편집본을 새 입력으로 삼아 다음 물체를 합성한다. 두 번째 경우 좌표와 관측을 새 입력에서 다시 확인한다. 모든 후속 세대에 합성 제한이 남는다.

### 배경과 경로를 함께 재생하기

위의 추적 파일을 사용한다. **모든 물체 순번을 쓰려면** `--tempo-scope clip`에 고정 FPS 해제와 표본 간격 1을 조합한다. 배경 동작도 빨라지거나 느려진다. 아래 예시는 정면 접근과 오른쪽 빗나감, 두 대조군을 각 배속에 맞춘 8편이다. `--item 1`은 전체 2배속의 정면 접근이다.

```sh
./scripts/vr -p "$P" --json edit plan "$V" --start 275 --stop 301 \
  --motion "$R/track.json" --paths front,miss_right,restore,remove \
  --tempos 1/2,2 --tempo-scope clip --fps 원래 --stride 1 --out "$R/clip.json"
./scripts/vr -p "$P" --json edit preview "$V" --queue "$R/clip.json" \
  --item 1 --at 25 --out "$R/last.png"
./scripts/vr -p "$P" --json edit render "$V" --queue "$R/clip.json" --apply
```

`--tempo-scope`를 지정할 때는 `--tempos`를 함께 쓴다. `--base`에서 `--paths`를 생략한 `clip`은 제거·원위치 대조군을 그대로 유지한다. `clip`은 물체 배속을 1로 놓고 선택한 배속을 공통 저장 배속에 곱한다. `--speed 3/2 --tempos 2`라면 저장 배속 3, 물체 배속 1이다. 결과의 두 값이 목록에 저장되므로 `--queue`에 옵션을 다시 붙이지 않는다. 여러 저장 배속과 교차해 같은 최종 설정이 나온 경우 첫 항목을 남긴다. 중복 정리 전 최대 64개다. [두 범위의 장수·길이 비교](SERIES.md#배속-적용-범위-선택)를 참고한다.

물체가 있는 편집 조건은 `edit plan`의 `items[].motion_quality`, 생성 후에는 `edit show`의 `motion_quality`를 확인한다. 직접 부모의 시간표와 편집 설정을 기준으로 계산한다. `warnings`는 검사 신호이며 `manual_checks`는 따로 검토할 항목이다.

| 확인할 항목 | 읽는 방법 |
|---|---|
| `last_pts_s`, `duration_s`, `fps_padding_s` | 출력 마지막 장의 시작 시각, 마지막 표시 길이를 포함한 끝, 고정 FPS로 채운 추가 시간이다. 단위는 초이며 분수 문자열이다. |
| `source_skipped`, `source_repeated`, `object_skipped`, `object_repeated` | 배경 원본과 물체 원본에서 각각 사용하지 않은 입력 순번 수, 동일 순번을 다시 쓴 출력 장수다. 빠르게 한 뒤 FPS를 고정하면 끝 장도 빠질 수 있다. |
| `path_complete`, `last_object_ordinal`, `object_frames`, `background_only_frames` | 마지막 물체 표본이 구간 끝 장까지 도달했는지, 마지막으로 쓴 물체의 입력 순번, 물체 표본이 있는 장수와 없는 장수다. 경로 중간 생략은 따로 확인한다. 제거만은 경로 도달 여부가 `null`이다. |
| `box_visible_frames`, `first_visible_output`, `last_visible_output` | 자른 뒤 보호 영역과 검은 가림 밖에 목표 박스가 조금이라도 남은 장수와 첫·끝 출력 순번이다. `clipped_frames`는 일부 잘림, `outside_frames`는 완전 이탈이다. 남은 영역의 가림은 `partially_masked_frames`, `fully_masked_frames`로 센다. 일부 잘림과 가림은 한 장에 동시에 생길 수 있다. |
| `max_axis_scale`, `inpaint_frames`, `alignment_fallbacks` | 화면 효과 전 물체 원본 박스 대비 목표 박스의 가로·세로 배율 중 최댓값, 주변 보간을 선택한 출력 장수, 복원용 정렬을 보류한 사유별 출력 장수다. 빈 배경을 처음부터 쓰지 않아도 주변 보간을 선택할 수 있다. |
| `object_alignment_fallbacks`, `alignment_fallback_frames` | 물체 장의 정렬 보류로 빈 배경 없이 분리한 사유별 출력 장수와, 복원·분리 중 하나라도 정렬을 보류한 출력 장수다. 한 장에서 두 역할이 겹치면 총계에 한 번만 포함한다. |
| `review_ordinals` | 시작·중간·끝, 가장 큰 배율, 가림·잘림·보간·배경만 나오는 구간과 역할별 정렬 보류 사유의 첫·끝 부근을 고른 **출력 순번**이다. `edit preview --at`에 한 번에 하나씩 넣는다. 전 장 검수는 별도다. |

위 예시의 출력 순번 25는 원본·물체 순번 300이고 표시 시작은 5/12초다. 같은 원본 구간의 물체만 2배속인 조건은 출력 순번 12에 물체 299, 13에는 물체 없음이다. [직계 편집본 비교](CLI_REVIEW.md)에서 기준 영상에 원본을 지정할 때는 출력 순번을 대응하는 원본 순번으로 바꾼다. 예를 들어 `--mode source --frames 287,288,300`으로 소실 전후와 끝을 비교한다.

물체만 1/2배속, `--stride 2`인 등간격 영상에서 출력 순번 5가 배경 10과 물체 5를 쓸 수 있다. 5만 정렬에 실패하면 `inpaint_frames`가 0이어도 `object_alignment_fallback` 경고가 뜬다. `edit preview --at 5`의 `removal_shift`와 `object_shift`를 각각 확인한다. 복원 쪽 경고는 `removal_alignment_fallback`이다. 물체가 끝났거나 목표가 원본 화면 밖이면 분리하지 않는다. 반대로 나중에 자르거나 가려도 분리 단계는 실행될 수 있다. 장수는 처리 선택을 나타낸다. 화소 변화나 결함 여부는 실제 영상에서 확인한다.

### 미리보기의 시각과 박스 읽기

`source_estimated`는 선택한 입력 장, `plate_estimated`는 사용한 빈 배경 장의 표시 시각이 추정값을 포함하는지 알려 준다. 각각 이전 편집 세대의 추정 기록도 포함한다. `estimated_time`은 **출력 구간 전체**에 대한 표시다. 입력·배경의 PTS에 누락 등 문제가 있거나 사용한 마지막 장의 길이를 추정했거나 조상에서 시각을 추정했다면 계획·미리보기·생성 결과 모두 참이다. 고정 FPS로 저장해 새 PTS가 규칙적으로 보여도 추정 기록은 남는다.

| 미리보기 항목 | 좌표 해석 |
|---|---|
| `removed_box`, `target_box` | 원래 물체를 지울 박스와 이동 목표다. `box_space`는 자르기 전 입력 영상의 표시 픽셀 경계다. 왼쪽 위를 원점으로 오른쪽·아래가 양의 방향이며 `x,y,w,h`는 좌상단과 너비·높이다. |
| `output_removed_box`, `output_target_box` | 자르기·반전·크기 변경을 적용하고 화면 안에 남은 사각형이다. `output_box_space`는 가림을 적용하기 전 출력 픽셀 경계다. 화면 밖이거나 해당 장에 목표가 없으면 `null`이다. |
| `target_box_has_uncovered_area` | 목표 박스에 보호 영역과 검은 가림을 제외한 면적이 조금이라도 남는지 표시한다. 사각형 일부가 남아도 마스크 모양, 차분 분리, 흐림 등에 따라 실제 물체가 보이지 않을 수 있다. |
| `object_pts`, `object_elapsed_s`, `object_estimated` | 물체를 가져온 장의 원시 PTS, 영상 시작 기준 표시 시각, 추정 시각 여부다. 원시 단위는 `source_time_base`다. 물체를 넣지 않은 장에는 세 값 모두 `null`이다. |
| `removal_max_rgb_delta`, `insertion_max_rgb_delta` | 같은 출력 장에서 공통 화면 효과·잡음을 적용한 원본과 제거만, 제거만과 합성 사이의 RGB8 최대 채널 절대차다. 0이면 두 출력이 같고, 삽입하지 않은 경우 삽입 차이는 `null`이다. 0보다 커도 정확한 추적, 잔상 제거 또는 자연스러운 경계를 증명하지 않는다. |

`sar`는 영상 한 픽셀의 가로 대 세로 비율이다. 박스 수치는 PNG 격자에 맞추며 여기에 SAR을 곱하지 않는다. SAR이 1이 아닌 영상을 정사각 픽셀로 표시하면 보이는 비율이 달라질 수 있다. 예를 들어 입력 박스 `[100,50,17,17]`에 `--crop 16,10,128,80 --mirror --size 64x40`을 적용하면 SAR이 4/3이어도 출력 박스는 `[13.5,20,8.5,8.5]`다.

## 승인한 박스, 빈 배경과 가림

`--motion`에는 JSON 파일 경로, JSON 객체 또는 표준 입력 `-`를 넘긴다. 아래는 같은 영상에 26개 박스가 검수된 경우에만 쓰는 서식이다. `LABEL_ID`와 숫자 3을 현재 유효한 승인 주석 ID와 판본으로, `VIDEO_ID`를 배경 영상 ID로 바꾼다. 모든 장에 **보임** 박스가 있어야 한다. `revision`을 지정하면 승인 판본이 달라졌을 때 중단한다. 박스 출처는 편집 키에 남고 승인이나 접촉·위험 판정은 복사하지 않는다.

```sh
./scripts/vr -p "$P" --json edit plan "$V" --start 275 --stop 301 \
  --motion '{"label":"LABEL_ID","revision":3,"plate":["VIDEO_ID",309],"align":32,"allow_inpaint":true,"occluder":[0,148,420,192]}' \
  --paths copy --tempos 2 --details --out "$R/plate.json"
./scripts/vr -p "$P" --json edit render "$V" --queue "$R/plate.json" --apply
```

| JSON 설정 | 입력과 확인할 점 |
|---|---|
| `observed` | `label` 대신 직접 지정하는 관측 박스다. 키는 입력 영상의 절대 순번, 값은 원본 표시 좌표의 `[x,y,너비,높이]`다. 첫 장과 마지막 장은 필수이며 중간은 표시 시간에 따라 보간한다. `frame track`의 파일은 `source`와 `method`를 유지한다. 영상 ID·지문·스트림·시각표를 대조한다. |
| `target`, `tempo` | 수동 목표 박스는 `observed`와 같은 형식이다. 배속 하나는 `"tempo":"3/2"`처럼 쓴다. 여러 배속은 `--paths current --tempos 1/2,1,2`로 지정한다. 목표·경로·배속을 모두 생략하면 원위치 재합성이다. |
| `projection` | `target` 대신 [가상 구의 투영](VIDEO.md#가상-카메라로-경로-만들기)을 사용한다. 가정값 `fx,fy,cx,cy`는 픽셀, `radius,x0,y0,z0,x1,y1,z1`은 m, `seconds`는 초다. 2~5,000장 구간에 적용한다. 물체 배속은 JSON의 `tempo`로 정한다. |
| `shape`, `polygon`, `feather`, `padding` | 기본 타원 `ellipse`, 사각형 `rect`, 다각형 `polygon`이 있다. 다각형은 `"polygon":[[0,0],[1,0],[1,1],[0,1]]`처럼 박스 안 0~1 좌표를 쓴다. 경계 너비와 제거 여백의 기본값은 각각 1px, 2px이다. |
| `plate`, `difference` | `[영상 ID 또는 이름, 순번]`으로 빈 배경을 정한다. 같은 표시 크기와 픽셀 종횡비가 필요하다. 배경이 없으면 주변 픽셀로 복원한다. 차분 분리는 빈 배경을 쓸 때 0~254의 정수로 지정한다. |
| `occluder` | 원본 좌표의 보호 사각형이다. 이 영역은 원래 화소를 유지한다. 보호 영역에 가려진 물체가 다른 위치로 이동해 보이는 조합은 보류된다. |
| `align`, `allow_inpaint`, `omit` | 4~64px 범위에서 빈 배경의 작은 이동을 찾는다. 자동 정렬이 보류된 장은 `allow_inpaint:true`로 주변 보간을 허용해야 한다. 전부 실패하면 다른 배경을 선택한다. `"omit":[277,280]`처럼 장을 직접 제외할 수 있다. 보간이 하나라도 있으면 `difference`는 끈다. |

`--details`의 `recipe.motion.alignment.steps`에서 장별 정수 변위나 보류 이유를, `omitted`에서 직접 제외한 순번을 확인한다. 생성 목록에는 정렬 결과가 저장되며 재현할 때 다시 추정하지 않는다. 구간 전체의 합성 가능 여부와 목표 박스 가시성을 검사하지만, 잔상·경계·그림자·가림은 [분리·복원 안내](MOTION.md)를 따라 직접 대조한다.

## 화면·시간 조건과 저장

| 옵션 | 의미 |
|---|---|
| `--crop x,y,w,h`, `--mirror`, `--size 210x170` | 원본 자르기 → 좌우 반전 → 해상도 순서로 적용한다. `--size 원래`는 자른 뒤 크기다. |
| `--brightness`, `--contrast`, `--gamma`, `--saturation`, `--hue`, `--blur` | RGB8 밝기·대비·감마, 채도·색조(도), 흐림 σ(px)다. 범위와 정밀도는 `edit options`에서 확인한다. |
| `--noise`, `--seed`, `--fixed-noise`, `--cover x,y,w,h` | 잡음 σ와 시드를 정한다. `--fixed-noise`는 모든 출력 장에 같은 무늬를 쓴다. 검은 가림은 마지막에 최종 출력 좌표로 적용한다. |
| `--speed 1,2`, `--stride 2`, `--fps 30` | 표시 배속, 입력 표본 간격, 고정 출력 FPS다. 간격만 바꾸면 구간 길이는 유지한다. 고정 FPS는 직전 표본을 유지하며 마지막 한 주기를 채운다. `--fps 원래`로 고정 격자를 해제한다. |

- 음수 목록은 `--brightness=-20,20`처럼 입력한다. 배속과 FPS에는 분수도 쓴다. 한 번에 직접 만드는 조건은 최대 64개다. [조합 규칙](SERIES.md)과 동일하게 잡음이 없는 시드 차이 등은 정리된다. 입력한 시간·화면 조건별로 모든 물체 경로와 배속을 적용한다.
- `--name`은 단건 이름이고 여러 편일 때는 조건 설명 뒤에 붙는다. `edit plan --out`과 `edit show --out`은 GUI에서 **E → Ctrl+O**로 읽을 새 목록을 쓴다. GUI의 **Ctrl+Shift+S**로 저장한 목록·초안은 `--queue`로 읽는다. CLI는 GUI의 작업 중인 초안이나 내장 대기열을 변경하지 않는다. 다른 프로젝트는 [원본·배경과 계보 대조](VIDEO.md#비교와-편집)를 통과해야 한다.
- `--queue`는 조건 전체를 지정한다. 목록에 다른 조건 옵션을 함께 넣을 수 없다. 생성할 때 `--item 5`를 붙이면 해당 항목만 처리한다. `--json` 결과의 `items[].id`로 영상을 찾는다. 새 항목은 `created`, 직접 입력이 같고 저장된 편집 설정이 같은 기존 항목은 파일 지문을 검사한 뒤 `skipped`다. 이름을 바꿔도 별도 생성되지 않는다. 보관함에 있는 영상은 `archived`를 확인한다. 같은 화소라도 입력이나 편집 기록이 다르면 다른 조건이다.
- 조건 검사에 실패하면 생성을 시작하지 않는다. 직접 입력과 빈 배경, `--base`, 조건 조회·재현 대상, 건너뛸 기존 결과는 조상 편집 조건과 장별 대응표를 대조한다. 무결성 오류가 있으면 해당 항목을 내보내거나 완료로 집계하지 않는다.
- 실제 등록은 한 편씩 수행한다. 취소하면 완료분은 유지한다. 개별 저장 실패 후에는 나머지 항목을 시도한다. 중단은 종료 코드 130, 일부 실패는 7이다. 전부 실패한 경우 기존 결과의 지문·계보 검증 오류만 있으면 5, 처리 실패가 있으면 6이다. `error.details`가 있으면 `failed`와 `pending`의 조건 순번과 개별 오류를 확인한다. 같은 목록으로 재시도하면 완료한 결과를 건너뛴다. 지문이 달라진 기존 결과는 덮어쓰지 않는다.
- 생성한 편집본을 `E`라는 셸 변수에 지정한 뒤 `./scripts/vr -p "$P" edit show "$E"`로 직접 부모, 편집 조건·버전, 환경, 물리 정답 제한을 확인한다. `./scripts/vr -p "$P" edit reproduce "$E" --apply`는 저장된 조건으로 새 사본을 만들고 모든 장의 RGB·표시 시간·부모 순번을 기존 결과와 비교한다. 컨테이너 파일 자체의 동일성을 보장하지 않는다.
- 같은 부모에서 변형하려면 `./scripts/vr -p "$P" edit plan "$V" --base "$E" --brightness=-20,20`처럼 쓴다. `V`는 직접 부모다. 이미 만든 결과에 다음 작업을 덧붙일 때는 `E`를 입력 영상으로 지정한다. 최종 MOV는 무손실 PNG RGB8이며 오디오와 화면 주석은 넣지 않는다. 연구용 데이터 포함과 검수는 [별도 절차](DATASETS.md)를 따른다.
