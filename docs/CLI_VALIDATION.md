# CLI 검증

기본 회귀는 [자동 검사](VALIDATION.md)에 포함된다. [새 모의 프로젝트](CLI.md)에서 `project verify`를 실행하고 [검토 시트](CLI_REVIEW.md)와 [연구용 출력](CLI_DATASET.md)을 만들어 원본과 대조한다. `scripts/check_cli_workflow.py`의 기존 실습 사본 대조에는 별도의 로컬 실습 자료가 필요하다.

`.venv/bin/python -B scripts/check_skill_discovery.py --codex /path/to/codex`는 Ubuntu에서 기존 Codex 실행 파일로 임시 홈·격리 네트워크의 앱 서버에 저장소 스킬 목록을 요청한다. 목록 발견, 자연어에 따른 선택, 명시적 호출, 실제 작업 완료는 따로 확인한다. 형식만 맞아도 사용자가 의도한 연구 작업을 정확히 수행한다는 보장은 없다.
