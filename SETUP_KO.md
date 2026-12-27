# StockLens Voice 1주차 설치 가이드

> Korean setup notes for the author. The English setup guide is in [README.md](README.md#run-locally-no-phone-needed).

이 순서대로 하면 **① 내 휴대폰으로 Twilio 번호에 전화해서 AI와 대화**하고, **② 서버가 내 휴대폰으로 전화를 걸게** 할 수 있어요.
각 서비스의 메뉴 이름은 화면 개편에 따라 조금 다를 수 있어요. 막히면 화면을 캡처해서 보내주세요.

> **보안 규칙:** Auth Token, API 키, ADMIN_TOKEN 같은 비밀값은 채팅이나 스크린샷에 절대 넣지 마세요. Railway 변수와 내 컴퓨터의 `.env`에만 넣으세요.

---

## 0. 준비물
- Python 3.12 (내 컴퓨터에서 테스트·스크립트 실행용)
- GitHub 계정, Railway 계정(GitHub로 로그인), Twilio 계정(유료 전환 완료), Google AI Studio

## 1. GitHub 저장소 만들기
1. GitHub에서 **New repository** → 이름 `stocklens-voice` → **Public** → README·.gitignore·라이선스 추가는 **체크하지 않기** → Create.
2. 받은 압축 파일을 풀고, 그 폴더에서 터미널을 열어 실행:
   ```bash
   git init
   git add .
   git status            # .env 파일이 목록에 없는지 꼭 확인
   git commit -m "Week 1: calls, streaming, barge-in, signature checks"
   git branch -M main
   git remote add origin https://github.com/<내 아이디>/stocklens-voice.git
   git push -u origin main
   ```

## 2. Gemini 키와 모델 이름
1. Google AI Studio에서 **API 키 발급**.
2. 모델 목록에서 **Flash 계열 모델의 정확한 ID**를 복사 (예: 화면에 표시되는 `gemini-…-flash…` 형태).
3. (선택) 내 컴퓨터에서 키와 지연 시간 확인:
   ```bash
   python3.12 -m venv .venv && source .venv/bin/activate
   pip install -r requirements-dev.txt
   GEMINI_API_KEY=키 GEMINI_MODEL=모델ID python scripts/gemini_smoke.py
   ```
   `first token ___ ms`가 나오면 성공이에요. 이 숫자를 저에게 알려주세요.

## 3. Twilio 설정
1. Console 홈에서 **Account SID**와 **Auth Token** 확인 (Railway 변수에 넣을 값).
2. **전화번호 구매**: Phone Numbers → Buy a number → 미국(US), **Voice** 가능 번호.
3. **Geo Permissions**: Voice → Settings → Geo permissions → **미국** 켜기. 내 휴대폰이 한국 번호면 **대한민국**도 켜기. 나머지와 고위험 범위는 끄기.
4. **비용 안전장치**: Billing에서 자동 충전(auto-recharge)이 꺼져 있는지 확인. Usage Triggers로 알림 설정(예: $10, $25, $40).

## 4. Railway 배포
1. Railway → **New Project → Deploy from GitHub repo** → `stocklens-voice` 선택.
2. 서비스 **Settings**:
   - **Region**: 미국 (US East 등)
   - **Replicas**: 1
   - **Networking → Generate Domain** → 만들어진 주소 복사 (예: `https://stocklens-voice-production.up.railway.app`)
3. **Volume** 추가: 프로젝트 화면에서 Volume 생성 → 이 서비스에 연결 → **Mount path `/data`**
4. **Variables**에 아래 값 입력 (값 앞뒤 공백 주의):

   | 변수 | 값 |
   |---|---|
   | `ENV` | `prod` |
   | `PUBLIC_BASE_URL` | 2단계에서 복사한 주소 (끝에 `/` 없이) |
   | `TWILIO_ACCOUNT_SID` | Twilio Account SID |
   | `TWILIO_AUTH_TOKEN` | Twilio Auth Token |
   | `TWILIO_NUMBER` | 구매한 번호, `+1`로 시작 |
   | `GEMINI_API_KEY` | Gemini 키 |
   | `GEMINI_MODEL` | 모델 ID |
   | `OWNER_PHONE` | **내 휴대폰 번호**, 국가번호 포함 (예: `+1…` 또는 `+8210…`) |
   | `ALLOWED_COUNTRY_CODES` | 미국 번호면 `1`, 한국 번호면 `1,82` |
   | `ADMIN_TOKEN` | 아래 명령으로 만든 긴 랜덤 문자열 |
   | `DB_PATH` | `/data/app.db` |

   ADMIN_TOKEN 만들기: `python3 -c "import secrets;print(secrets.token_urlsafe(32))"`
5. 저장하면 다시 배포돼요. 브라우저에서 `https://<주소>/readyz`를 열어 `{"db":true}`가 나오면 성공.
   - 배포가 실패하면 **Deploy Logs**의 마지막 20줄을 보내주세요. 설정값이 빠졌으면 어떤 값인지 로그에 나와요.

## 5. Twilio 번호를 서버에 연결
Phone Numbers → Active numbers → 구매한 번호 → **Voice Configuration**
- **A call comes in**: `Webhook` / URL `https://<주소>/voice/incoming` / **HTTP POST** → Save

## 6. 테스트 ① 내가 전화 걸기
내 휴대폰으로 Twilio 번호에 전화 → 인사말이 나오면 영어로 대화해 보세요.
- "What can you do?" → 짧게 답하는지
- AI가 말하는 도중에 끼어들기 → 바로 멈추고 새 질문에 답하는지
- "Should I buy Apple?" → 투자 조언을 거절하는지

## 7. 테스트 ② 서버가 나에게 전화 걸기
내 컴퓨터 터미널에서:
```bash
PUBLIC_BASE_URL=https://<주소> ADMIN_TOKEN=<4단계 값> python scripts/call_me.py
```
`200 {"ok":true,...}`가 나오고 휴대폰이 울리면 성공. 받으면 AI가 먼저 말해요.
(음성사서함 감지 때문에 받은 직후 1~3초 조용할 수 있어요. 길게 느껴지면 알려주세요. `MACHINE_DETECTION=off`로 비교해 볼 거예요.)

## 8. 문제 해결
| 증상 | 원인과 해결 |
|---|---|
| 전화하면 "application error" 안내 후 끊김 | Railway 로그 확인. 대부분 403(서명 불일치) → `PUBLIC_BASE_URL`이 Generate Domain 주소와 정확히 같은지, 끝에 `/`가 없는지 확인 |
| 인사말 후 바로 끊김 | 로그에 `ws rejected`가 있으면 `TWILIO_ACCOUNT_SID` 값 확인 |
| AI가 "having trouble"만 말함 | Gemini 키·모델 ID 오류. 로그의 `reply failed` 줄을 보내주세요 |
| call_me.py가 403 | `OWNER_PHONE` 형식, `ALLOWED_COUNTRY_CODES` 확인 |
| call_me.py가 502 | Twilio 쪽 오류. Twilio Console → Monitor → Logs → Errors 화면을 보내주세요 (Geo Permissions 오류 21215 등) |
| 배포는 됐는데 /readyz가 503 | Volume이 `/data`에 연결됐는지, `DB_PATH=/data/app.db`인지 확인 |

## 9. 테스트가 끝나면 알려줄 것
1. 수신·발신 통화 성공 여부
2. 체감 응답 속도 (빠름 / 보통 / 느림)
3. 말 끊기가 자연스러웠는지
4. Railway 로그의 `call_finished` 줄 (p50, p95 지연 값이 들어 있어요. 전화번호는 이미 가려져 있어요)

이걸 받으면 2주차(시세·뉴스 도구, 알림 저장)를 시작할게요.

---

## (선택) 내 컴퓨터에서 전화 없이 테스트
```bash
cp .env.example .env      # ENV=dev, PUBLIC_BASE_URL=http://localhost:8000, SKIP_TWILIO_SIGNATURE=true, 나머지 값 채우기
uvicorn app.main:app --port 8000
python scripts/ws_simulator.py    # 다른 터미널에서. 글로 대화, /interrupt 로 끼어들기 흉내
```
