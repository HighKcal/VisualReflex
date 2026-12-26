# 1080p 실사 프레임 대조

[공개 Bobcat 원본](VALIDATION.md)을 준비하고 `PYTHONPATH=src .venv/bin/python -B scripts/check_full_hd.py`를 실행한다. 별도 시스템 Python의 GStreamer가 필요하다. 주 앱은 이 독립 디코더에 의존하지 않는다.

`artifacts/qa/full-hd` 아래 실행별 기록에서 1920×1080 VP8의 순차·역방향·임의 위치, 표시 시간, 편집 결과와 복원을 비교한다. 색 변환·장 길이 해석은 디코더마다 다를 수 있다. 같은 디코더의 반복 재현과 다른 구현에서의 대조를 분리한다. 탐색 소요 시간에는 모델 추론이나 센서 지연이 포함되지 않는다.
