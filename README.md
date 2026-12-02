# CIVIQ
CIVIQ（シビック）｜例規に基づく行政業務自律型AI。業務自動化・AI審査・決裁管理・残工程自律完遂・ローカル処理とクラウドAIの統合。

## 勤務日誌の入力検証

Python 3.13の標準ライブラリで、1件の勤務日誌をJSONとして受け付けます。勤務日と開始・終了の実日時を別の項目で保持し、JSTの日時から整数分の所要時間を算出します。従事者は共通IDの配列で指定します。

合成データの実行例（PowerShell）

```powershell
'{"event_id":"E1","duty_date":"2026-10-04","category":"dispatch","starts_at":"2026-10-04T23:45+09:00","ends_at":"2026-10-05T00:15+09:00","participant_ids":["P1","P2"],"dispatch_type":"synthetic"}' | python -B -m civiq.duty_log
python -B -m unittest discover -s tests -v
```

例の出力には `duration_minutes: 30` が含まれます。入力エラーは標準エラーに通知され、終了コードは2です。勤務予定との突合、時間外・手当の規程適用、帳票と実績照合の工程は [Issue #2](https://github.com/haji84/CIVIQ/issues/2) にあります。
