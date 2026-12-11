# 종목 대시보드 (다종목 탭)

한 사이트에서 종목별 탭으로 전환합니다. 종목마다 레버리지 ETF 괴리율(있을 때), 가격·전망, 다음 거래일 예측, 옵션, 공매도, 키워드 뉴스, 경제지표를 보여줍니다.

```
GitHub Actions (화~토 08:40 KST)
  └ scripts/fetch_data.py
      ├ 공통 1회: 시세 일괄 다운로드, 경제지표·S&P500 시장폭, FINRA 일별 공매도, Chronos-2 모델
      └ 종목별: public/data/{티커}.json   +   탭 목록: public/stocks.json
           └ Vercel 자동 재배포 → public/index.html (탭 화면), api/news.js (뉴스 실시간 검색)
```

## 종목 추가·삭제 (`config.json` → `stocks`)

```json
{
  "underlying": "IREN",            // 기초자산 티커
  "label": "IREN",                 // 탭에 표시할 이름
  "leveraged": ["IRE:2", "IREG:2", "IREX:2"],   // 비우면([]) 개별 주식 모드
  "news_keywords": [{ "q": "아이렌", "lang": "ko" }, { "q": "IREN Limited", "lang": "en" }],
  "peers": [ { "key": "CIFR", "name": "Cipher Mining", "group": "동종·관련 종목", "source": "yahoo", "symbol": "CIFR", "kind": "price" } ]
}
```

- 탭 순서는 `stocks`의 순서와 같습니다. 주소 `…/#QNT`로 특정 종목 탭을 바로 열 수 있습니다.
- 경제지표(`macro`)는 모든 종목이 공유하고, `peers`는 그 종목 탭에만 '동종·관련 종목'으로 붙습니다.
- `config.json`을 커밋하면 워크플로가 자동으로 다시 실행됩니다. 종목이 늘수록 실행 시간이 조금씩 늘어납니다(종목당 약 1~2분).
- 일부 종목만 다시 계산: `python scripts/fetch_data.py --only QNT`
- 이전 버전에서 옮겨 오는 경우: 예전 `public/data.json`과 `data/forecast_log.csv`는 지워도 됩니다(예측 로그는 이제 종목별 `data/forecast_log_{티커}.csv`).

현재 종목: **IREN**(레버리지: IRE·IREG·IREX, 모두 2배) · **Absci (ABSI)** · **Quantinuum (QNT, 2026-06-04 상장)**

## 화면 구성 (탭마다 동일)

오늘의 요약(자동 이벤트 + 데이터 상태) → 괴리율·ETF 비교(레버리지 종목만) → 가격·전망 → 다음 거래일 예측 → 옵션 → 공매도 → 키워드 뉴스 → 경제지표. 탭에는 종가·등락률, 이벤트 수, 데이터 이상(⚠)이 표시됩니다.

- 상장 이력이 짧은 종목(예: QNT)은 GJR-GARCH(200거래일 미만)와 방향 확률(학습 표본 부족)을 자동으로 생략하고 이유를 표시합니다. 이력이 쌓이면 자동으로 켜집니다.

## 괴리율 정의

| 항목 | 계산 |
|---|---|
| 일간 괴리(%p) | ETF 일간수익률 − 배율 × 기초자산 일간수익률 |
| 추적오차 | 일간 괴리의 표준편차 |
| 총 누적 괴리 | ETF 누적수익률 − 배율 × 기초자산 누적수익률 |
| └ 복리효과 | 일간 리밸런싱 이론치 − 배율 × 기초자산 누적 (구조적으로 생기는 부분, 횡보·고변동 구간에서 음수) |
| └ 추적비용 | ETF 실제 누적 − 일간 리밸런싱 이론치 (보수·비용·운용오차) |
| 연간 변동성손실 | −(L² − L)σ²/2, 최근 60일 변동성 기준 근사 |

- 종가는 배당·분할을 반영한 수정종가입니다.
- 배율을 적지 않으면 최근 60거래일 회귀계수(β)를 가장 가까운 표준 배율(±1, 1.5, 2, 3)로 반올림해 씁니다. 직접 지정하려면 `NVDU:2`, `SQQQ:-3`처럼 적으세요.
- 이 지표는 거래소 공시 괴리율(시장가격과 NAV의 차이)과는 다릅니다.

## 처음 설정 (한 번만)



1. **GitHub에 올리기**: 새 저장소를 만들고 이 폴더 **안의 내용**을 저장소 최상위에 업로드합니다. `.github`, `api`, `data` 폴더도 함께 올려야 합니다. 웹 업로드에서 `.github`이 빠지면 Add file → Create new file로 `.github/workflows/update.yml`을 직접 만드세요.
2. **Actions 쓰기 권한**: 저장소 Settings → Actions → General → Workflow permissions에서 **Read and write permissions**를 선택합니다.
3. **첫 데이터 생성**: Actions 탭 → "종목 대시보드 데이터 갱신" → **Run workflow** 실행. 끝나면 `public/stocks.json`과 `public/data/*.json`이 실제 데이터로 바뀝니다. 업로드 직후에는 데모 데이터가 들어 있습니다.
4. **Vercel 연결**: Vercel → Add New → Project → 이 저장소를 Import하고, 설정은 그대로 둔 채 Deploy합니다. `vercel.json`에 따라 빌드 없이 `public/` 폴더만 배포됩니다.

이후에는 매 거래일 자동으로 갱신됩니다.

## 경제지표 (`config.json` → `macro`)

| source | 설명 | 필수 항목 |
|---|---|---|
| `yahoo` | Yahoo Finance 티커 | `symbol` (예: `^VIX`, `GC=F`) |
| `fred` | FRED 시리즈 (API 키 불필요) | `symbol` (예: `DGS2`, `BAMLH0A0HYM2`) |
| `cboe_pcr` | CBOE 주식 풋콜비율(PCCE). 날짜별 페이지에서 읽어 `data/pcce.csv`에 누적 | - |
| `breadth` | S&P500 구성종목 중 이동평균선 위 종목 비율 (S5TH=200, S5FI=50) | `ma` |
| `derived` | 두 지표의 비율(`ratio`)·차이(`diff`) | `op`, `a`, `b` (다른 지표의 key) |

- `kind`: 금리·스프레드·비율처럼 수준이 의미 있는 지표는 `level`(전일 대비 변화폭), 가격은 `price`(변화율)
- TradingView 티커 대응: DXY→`DX-Y.NYB`, XAUUSD→`GC=F`(선물), US30Y→`^TYX`, US10Y→`^TNX`, US02Y→FRED `DGS2`, NAS100→`NQ=F`, CL1!→`CL=F`, BTCUSDT→`BTC-USD`, USDJPY→`JPY=X`, KOSPI200→`^KS200`
- 주의: FRED는 하루 늦게 반영되고, 하이일드 스프레드는 최근 3년치만 제공됩니다. PCCE는 CBOE 웹페이지 구조가 바뀌면 수집이 멈출 수 있습니다(로그에 경고 표시). S5TH/S5FI는 현재 구성종목 기준으로 계산하므로 TradingView 값과 약간 다를 수 있습니다.

## 옵션 (`config.json` → `options`)

기초자산의 근월 만기 N개(`expiries`, 기본 6)에 대해, 현재가 ±`strike_band`(기본 30%) 범위 행사가의 콜·풋 미결제약정, 거래량, IV를 보여줍니다. 만기별 풋콜비율, Max Pain, ATM IV도 함께 표시합니다.
- Yahoo Finance는 **미국 상장 종목만** 옵션을 제공합니다. 국내 종목이면 이 섹션은 비어 있습니다.
- 미결제약정은 OCC가 매일 아침 집계하는 전 거래일 기준 값입니다.

## 다음 거래일 예측 (`scripts/forecast.py`)

| 구분 | 내용 |
|---|---|
| 기술적 신호 (실무) | Supertrend(10,3), MACD(12,26,9), ADX(14), 볼린저밴드(20,2), 일목균형표, RSI(14) |
| 가격 범위 (80% 구간) | ATR 밴드(±1 ATR), GJR-GARCH(1,1)-t, Chronos-2(VIX·SOX·10년물·달러 공변량), 둘의 평균 앙상블, 피벗 포인트(참고선) |
| 방향 확률 | LightGBM. 수익률·기술지표·거시지표 28개 특징, 20거래일마다 재학습 |
| 레버리지 환산 | 앙상블 범위 × 배율, 1일 변동성 손실(bp) |
| 성적표 | 최근 60거래일 워크포워드(그날까지의 정보만 사용): 구간 적중률, 중앙값 오차 vs 랜덤워크, 방향 적중률, Brier |
| 예측 로그 | `data/forecast_log.csv`에 매일 저장, 다음 날 실제 종가로 채점 |

- Chronos-2(약 1.2억 파라미터)는 Hugging Face에서 처음 한 번 내려받아 Actions 캐시에 보관하고 CPU로 실행합니다. 끄려면 `config.json`의 `forecast.chronos`를 `false`로 바꾸세요.
- 데이터 기간: 5년 일봉.

## 공매도 (FINRA, 무료·비상업적 이용)

- **일별 공매도 거래 비율:** FINRA Daily Short Sale Volume 파일(`cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt`)에서 대상 종목만 뽑아 `data/short_volume.csv`에 누적합니다. 장외(TRF/ADF) 보고분 기준이라 거래소 체결분이 빠져 있고, 잔고가 아니라 그날 거래 중 공매도 비중입니다.
- **공매도 잔고:** FINRA Equity Short Interest API에서 월 2회(15일·월말 결제일) 값을 가져옵니다. 유통주식 대비 비율은 Yahoo의 현재 유통주식 수로 나눈 근사치이고, ETF는 유통주식 정보가 없어 비율이 비어 있을 수 있습니다.
- 미국 시장에는 '일별 공매도 잔고' 공시가 없습니다.

## 키워드 뉴스

- 대시보드에서 키워드를 입력하면 `api/news.js`(Vercel 서버리스 함수)가 Google News RSS를 검색합니다. 별도 키나 설정이 필요 없습니다.
- `config.json`의 `news_keywords`는 버튼으로 표시되고, 매일 미리 수집해 둡니다. 실시간 검색이 실패하면 이 수집본을 보여줍니다.
- 로컬 `python -m http.server`로 열면 실시간 검색은 동작하지 않습니다. 로컬에서 시험하려면 `npx vercel dev`를 쓰세요.

## 로컬 실행

```bash
pip install -r requirements.txt
python scripts/fetch_data.py                 # config.json 기준
python scripts/fetch_data.py --only IREN     # 일부 종목만
python scripts/fetch_data.py --demo          # 네트워크 없이 합성 데이터
python -m http.server -d public 8000         # http://localhost:8000 (뉴스 실시간 검색은 vercel dev에서만)
```

## 참고

- 데이터는 Yahoo Finance 비공식 API(yfinance)를 씁니다. 가끔 조회가 실패하거나 지연될 수 있습니다.
- 전망 섹션은 이동평균, RSI, 변동성, 애널리스트 목표가를 자동으로 정리한 것이며 투자 권유가 아닙니다.
- GitHub Actions의 cron은 수 분에서 수십 분 늦게 실행될 수 있습니다.
