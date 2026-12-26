# Studio 인수인계

초기 Studio 0.1.0의 프로젝트 DB 형식은 3, CLI 응답은 `visualreflex.cli/1`이다. [실행](../README.md), [GUI 안내](START.md), [CLI](CLI.md), [검증](VALIDATION.md)을 먼저 확인한다.

- `project.py`가 원본 사본과 SQLite, `media.py`가 표시 순서·시각, `render.py`가 편집과 재현을 담당한다. `ui`와 `cli`는 이 코드를 공유한다.
- `labels.py`의 승인·철회 이력, `split.py`와 `exposure.py`의 교차 판본 연결, `releases.py`의 고정 판본, `exchange.py`의 출력과 복원은 같은 원장을 기준으로 검증한다. 한 묶음의 고정 분할이 여러 개라면 원래 근거를 조회한다.
- 과거 사건 구간과 편집 영상으로 물리적 정답이나 조기 경보 성능을 추론하지 않는다. 별도 계측·규칙·검수가 필요한 사항은 연구자가 결정한다. 소스만 버전 관리하며 자료·보관본·지역 설정·검증 산출물은 저장소에서 제외한다.
