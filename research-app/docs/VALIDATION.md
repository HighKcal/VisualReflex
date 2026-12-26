# 회귀 검사와 공개 입력

[설치](../README.md) 후 `research-app`에서 `./scripts/python scripts/check.py`를 실행한다. 모의 영상은 테스트에서 직접 생성한다. 테스트 결과, 소스 사본과 환경은 로컬 `artifacts/qa/runs`에 남는다. `run.json`의 종료 상태, 실행 중 소스 변경 여부, `tests.log`의 누락·건너뜀을 함께 본다. 최초 0.1.0 인수 기준은 세 촬영 파일을 준비해 자동 검사 487건이 통과한 상태다.

## 선택적 실사 자료

저장소에는 영상을 포함하지 않는다. 출처·사용 조건을 확인하고 허용된 원본만 파일명 그대로 저장소 루트의 `data/real/`에 준비한다. 지문이 다르면 같은 검증으로 보고하지 않는다. 표시 시각은 촬영 시계와 다를 수 있다. 실제 거리, 접촉, 위험이나 회피 효과를 입증하는 표본이 아니다.

| 원본과 출처 | 로컬 SHA-256 | 확인 사항 |
|---|---|---|
| [Skyballslowmotion.ogv](https://commons.wikimedia.org/wiki/File:Skyballslowmotion.ogv) · Bcjordan, 2009 · [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) | `73c210bb297affc19cbf7c050c20069765198d86758dca24897eb9a3b5453d69` | 224×64, Theora, 77장, 원시 PTS −1~75, 시간값 있는 빈 패킷 1개 |
| [Throwing-slowmotion-man2013.ogv](https://commons.wikimedia.org/wiki/File:Throwing-slowmotion-man2013.ogv) · Nesnad, 2013 · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | `36407d7edaa0c2b8fc8c1072a033674a8a5d71aad636c60f9b6c07b433abf89d` | 420×340, Theora, 418장, 1/30초 간격, 원시 PTS 0~417 |
| [Bobcat (Lynx rufus)](https://commons.wikimedia.org/wiki/File:Bobcat_(Lynx_rufus).webm) · USFWS/NCTC, 2014 | `9ba87be0eed5ac0b97cb31a222734919526e2ea4c78669939f57000490718390` | 1920×1080, VP8, 520장, [독립 디코드와 실사 처리 시간](FULL_HD.md) |

실사 투척 원본에는 `./scripts/python scripts/check_motion_real.py`로 [물체 분리와 배경](MOTION.md)을 확인한다. [추적 화면](TRACKING_UI.md), [시간표와 경로 캐시](TRACK_PERFORMANCE.md), [CLI 검증](CLI_VALIDATION.md)도 참고한다.
