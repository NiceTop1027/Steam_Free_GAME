# SpectraFix

**Steam 언락커가 만든 lua / acf / manifest 를 실제로 설치·다운로드되게 고쳐주는 Windows 앱.**

![SpectraFix 화면](screenshot.png)

## 다운로드

[Releases](../../releases) 에서 최신 `SpectraFixApp.exe` 를 받아 실행하세요.

- 설치 없음 · 단일 실행 파일
- 관리자 권한 요구 없음
- 게임 이름을 **Steam 상점 검색**으로 찾아서 추가

## 사용법

1. `SpectraFixApp.exe` 실행
2. 검색창에 게임 이름 입력 → 결과에서 게임 선택 → **선택 추가**
3. 목록에서 **전체 보정** 클릭
4. Steam 라이브러리에서 해당 게임 **설치** 클릭

게임을 여러 개 추가해 한 번에 보정할 수 있습니다.

### 표시 상태

| 상태 | 의미 |
|---|---|
| 정상 | 키·manifest·acf 가 모두 준비됨 |
| 보정 필요 | 키/manifest 누락 — [전체 보정] 실행 |
| 출시 전/불가 | 공개 depot 이 없어 아직 설치 불가 |
| 설치됨 | Steam 에 이미 설치된 상태 |

## 무엇을 고치나

- 0으로 채워진 껍데기 복호화 키 제거
- 커뮤니티 키/토큰 DB 에서 실제 키·`addtoken` 확보
- 부족한 lua/manifest 는 Walftech 에서 자동 보강
- manifest 를 `depotcache` 에 배치하고 GID 를 실제 값으로 교체
- `Invalid content configuration` 앱은 appinfo 에 `oslist=windows` 주입
- 가짜 "설치 완료" acf 를 재설치 상태로 복구
- macOS/중국 리전 depot, 설치 스크립트 depot 제외

Walftech 보강 시 Edge(또는 Chrome) 창이 잠깐 뜹니다. Cloudflare 게이트 때문이며, 자동으로 닫힙니다.

## 요구 사항

- Windows 10/11
- Steam + **OpenSteamTool(OST)** 훅이 설치되어 있어야 합니다
- `<Steam>\opensteamtool.toml` 의 manifest URL 은 `steamrun` 권장 (기본 `opensteamtool` 은 403)

```toml
[manifest]
url = "steamrun"
```

## 소스에서 실행

```bat
pip install -r requirements.txt
python SpectraFixGUI.py
```

CLI:

```bat
SpectraFix.bat              전체 보정
SpectraFix.bat 730          특정 AppID 보정
SpectraFix.bat --check      점검만
SpectraFix.bat --restart    보정 후 Steam 재시작
```

## EXE 빌드

```bat
pip install pyinstaller playwright
pyinstaller --noconfirm --clean --onefile --windowed ^
  --name SpectraFixApp --icon icon.ico ^
  --collect-all playwright --collect-all greenlet ^
  --hidden-import SpectraFix SpectraFixGUI.py
```

## 알려진 제한

- **출시 전(coming soon)** 게임은 공개 depot 이 없어 설치할 수 없습니다.
- **Denuvo / SteamStub** 게임은 실행용 티켓이 별도로 필요합니다.
- Steam 라이선스 우회 방식이므로 계정 제재 가능성은 항상 있습니다.

## 라이선스

MIT
