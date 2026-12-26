# 실사 추적 화면 대조

[투척 원본](VALIDATION.md)을 준비한 뒤 `QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/python -B scripts/check_tracking_ui.py`로 검사한다. `artifacts/qa/tracking-ui`에 실행별 근거를 기록한다.

[화면 조작](VIDEO.md)과 [분리·복원](MOTION.md)을 연결해 위치 키와 저장된 편집 대응을 확인한다. 자동 입력은 화면 동작을 검사한다. 독립적인 사람이 물체 위치와 실제 접촉을 판독하는 절차는 별도로 수행한다.
