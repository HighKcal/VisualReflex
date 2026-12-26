---
name: visualreflex-review-labels
description: VisualReflex의 사건·충돌 위험 라벨을 검색하고 초안, 미검수·독립 판독 의뢰와 불일치, 근접 통과 근거, 미탐 사건별 시각 근거와 수정 이력을 검토할 때 사용한다. 자동 승인이나 새로운 위험 탐지 모델의 추론을 수행하지 않는다.
---

# 사건 근거와 라벨 검수

저장소 루트 또는 research-app에서 `./scripts/vr -p "$P" --json`으로 실행한다. P는 대상 프로젝트 폴더다. 검토 요청은 조회와 프로젝트 밖의 새 근거 자료 생성으로 처리한다. 변경 요청이 있을 때만 허용된 단계에 `--apply`를 붙인다. 검토 자료와 사용자 영상은 로컬에 둔다.

## 검토할 대상을 좁힌다

- `project status`로 전체를 파악한다. `label events`는 사건, `label list`는 영상·물체·보호 대상별 주석, `video list --unworked`는 활성 주석이 없는 영상이다. 같은 사건의 파생본을 독립 사건으로 세지 않는다. `--limit`과 `next_offset`으로 이어 본다.
- `--filter pending`은 검수 필요, `stale`은 상위 기록·근거 변경, `unknown`은 접촉 또는 위험 판단 불가다. 미작업, 철회, 판단 불가, 전 구간 확인 후의 비위험 판정을 분리한다. `approved` 표시만으로 현재 유효성이나 독립 판독을 단정하지 않는다. 파일 누락·지문 불일치는 `project verify`로 범위를 조사하고 원본 복구 전에는 검수 근거가 충분하다고 보고하지 않는다.
- `label audit`에서 제출 근거 부족, 상충, 화면 운동 검토 후보를 찾는다. `label show LABEL`, `label history LABEL`, `label trace LABEL --kind box`로 판본, 판정 기준, 개입, 대상, 좌표 공백을 대조한다. 진입 방향과 화면 운동, 크기 변화와 실제 접근은 서로 다른 관측이다. 후보를 오류로 확정하지 않는다.

## 근거를 직접 검토한다

`review queue --filter pending --out NEW` 또는 외부 평가의 사건 ID 배열로 `review queue --events FILE --out NEW`를 쓴다. 모든 누락 ID를 보고한다. 종료 7이면 `error.details`의 완료된 시트와 누락 목록도 보존한다. 한 사건에 주석이 여러 건일 수 있고 일부만 표본화한다. 요청한 미탐 목록과 실제 미탐 검증을 구분한다.

파일 목록만 보고 끝내지 않는다. 실제 PNG를 열고 `review sheet VIDEO --label LABEL --start A --stop B --focus --out NEW`로 불확실한 장을 대조한다. 박스가 없으면 확대 옵션을 뺀다. 순번은 0 시작이고 끝은 제외한다. 별도 근거 영상은 동기화 범위도 확인한다. ID·수정본·근거 순번·확인한 사실·추가로 필요한 계측·파일 경로를 묶어 보고한다.

`review verify DIR --sha256 HASH`로 응답의 `manifest_sha256`과 다시 그린 시트를 대조한다. 목록의 `videos`는 영상 ID를 키로 쓴다. 많은 PNG를 한 번에 열면 출력이 잘릴 수 있다. 한두 장씩 나눠 확인한다. 전체 궤적은 `label trace LABEL --out NEW.csv`로 보관하거나 반환 개수와 `next_offset`을 확인한다.

## 독립 판독과 근거

- `study cases`로 사건·일반 구간의 미판독, 1인, 불일치, 근거 변경, 기존 승인과의 충돌을 나눈다. `decision`은 의뢰의 판독값이다. 평가에 제공되는 판정은 `dataset fitness --version ID --details`의 `confirmed`와 사유로 다시 확인한다. `study history --case ID`는 비공개다. 기존 승인·다른 답·제안을 독립 판독자에게 미리 보여 주지 않는다.
- 촬영과 판단 규칙이 합의된 경우만 [의뢰 양식](../../../research-app/docs/STUDY.md)을 채운다. 같은 촬영의 발췌·시점은 같은 촬영 묶음에 둔다. 실제 개입·비접촉 위험과 기준 시각, 측정 불확실성을 확인하고 `study evidence CASE FILE`로 외부 근거를 대조한다. `direction_recognized`는 표기만 검사한다. 실공간 방향은 규약의 `direction_codes`와 축, 실제 근거를 대조한다. 불명확하면 방향을 비우고 사유를 쓴다. 복수 시점은 `reference_time_status`와 `--details`의 `reference_time.critical`을 대조한다. `agreed`여도 시간 근거로 보류될 수 있다. 별개 의뢰 간 `conflict`는 `reasons`에서 접촉 후보와 위험 기준의 공통 시각을 확인한다. 시각 비교에는 ns 정수를 보존하는 파서를 쓴다. `max_pair_skew_ns` 등 없는 수치나 규칙을 임의로 정하지 않는다.
- 요청받은 제안은 `study suggest CASE --data FILE --actor Codex --apply`로 남긴다. 사람의 독립 판독과 조정을 대행하지 않는다. 철회가 요청되면 사유와 기존 이력을 보존한다.

## 초안과 이력

`./scripts/vr label options`의 JSON 필드를 참고한다. `label draft VIDEO --data FILE --actor Codex --apply`에서 실제 에이전트 이름과 근거를 기록한다. `frame track`의 출처가 일치하는 제안은 동일 구간에서 `--track FILE`로 연결한다. 실사에서 판정 근거가 없거나 물체를 합성했다면 접촉·위험을 판단 불가로 유지한다. 추적 유사도는 정답 신뢰도가 아니다.

수정 전 현재 판본을 확인한다. `label revise LABEL --rev N --reason "근거" --data PATCH --actor Codex --apply`에서 track은 전체를 교체한다. 충돌하면 최신 이력을 다시 읽고 근거를 대조한다. 제출은 별도 검수 대기 전환이다. 최종 승인과 승인본 변경은 Studio 검수자에게 남긴다. Studio가 쓰기 중이면 잠금을 풀지 말고 [공동 사용과 복구](../../../research-app/docs/RECOVERY.md)를 확인한다. CSV·JSONL·COCO 반입은 [CLI 안내](../../../research-app/docs/CLI.md)에 따라 출처 연결과 분할 영향까지 검사한다.
