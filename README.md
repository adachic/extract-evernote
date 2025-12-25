# Evernote Export Script

Evernote API を使って全ノートをローカルに抽出します。

⚠️ 注意

このツールは Evernote API を利用し、ユーザー自身が管理するノートを
ローカルにバックアップ・解析する目的で提供されています。
Evernote の利用規約および API 利用条件を確認のうえ、自己責任で使用してください。

## Setup

```
pip install -r requirements.txt
```

## Usage

1. Evernote の Developer Token を取得して環境変数に設定します。

```
export EVERNOTE_TOKEN=YOUR_TOKEN
```

2. 実行します。

```
python extract_evernote.py --output ./evernote_export
```

サンドボックス環境を使う場合は `--sandbox` を付けてください。
既存の出力がある場合は自動で再開します（`--no-resume` で無効化）。

## OAuth でアクセストークンを取得する

Consumer Key/Secret を使う場合は OAuth フローでアクセストークンを取得できます。

```
export EVERNOTE_CONSUMER_KEY=YOUR_KEY
export EVERNOTE_CONSUMER_SECRET=YOUR_SECRET
python extract_evernote.py --oauth --oauth-callback https://localhost/
```

表示された URL をブラウザで開き、許可後に出てくる verifier を入力すると
アクセストークンが表示されます。それを `EVERNOTE_TOKEN` に設定して実行してください。
404 になってしまう場合は、遷移先 URL の `oauth_verifier` をコピーして入力します。


## Output

- `./evernote_export/<notebook>/<note>/note.enml`
- `./evernote_export/<notebook>/<note>/note.md`
- `./evernote_export/<notebook>/<note>/note.json`
- `./evernote_export/<notebook>/<note>/resources/*`

## Notes

- ノート名やリソース名は安全なファイル名に変換されます。
- `note.md` は簡易的な変換です。必要なら強化できます。
- ノートの数が多い場合は時間がかかります。
- レートリミットが発生した場合は待機して自動再開します。

## Troubleshooting

- `rateLimitDuration` が出る: 指示された秒数だけ待って再開されます。再実行しても OK です。
- `File name too long`: リソース名を短縮して保存します。
- `ModuleNotFoundError: evernote3`: `pip install -r requirements.txt` を実行してください。
