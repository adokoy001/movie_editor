# KOMA Desktop

Windows・macOS・Linux 向けのローカル動画編集アプリです。画面には Python の Tk、画像の読み込みと動画の書き出しには FFmpeg を使用します。ブラウザやローカルWebサーバーの起動は不要です。

## 起動

Python 3.10 以降と Tk 8.6 以降、および `ffmpeg` と `ffprobe` が必要です。FFmpeg は H.264（libx264）・AAC・drawtext を含むビルドを使用してください。日本語テロップには端末の日本語フォントを使用します。

| OS | 準備の例 | リポジトリのルートで実行 |
|---|---|---|
| Windows | python.org の Python を導入。FFmpeg の `bin` を PATH に追加 | `py desktop/koma.py` |
| macOS | python.org の Python を導入。Homebrew の場合は `brew install ffmpeg-full` | `python3 desktop/koma.py` |
| Ubuntu / Debian | `sudo apt install python3-tk ffmpeg fonts-noto-cjk` | `python3 desktop/koma.py` |

Pythonの追加パッケージは不要です。Tk の動作は `python -m tkinter`、FFmpeg の導入は `ffmpeg -version` と `ffprobe -version` で確認できます。Windowsでは `python` を `py`、macOS・Linuxでは `python3` に読み替えてください。[FFmpeg 配布元](https://ffmpeg.org/download.html)

## 編集

- 「＋ 動画・画像」で素材を追加します。静止画の初期表示時間は3秒です。
- クリップを選び、開始・終了の秒数、テロップ、元音声の音量を変更します。「設定を反映」でプレビューに反映します。
- 「合成」タブの「副素材を選ぶ」で、選択中のカットにもう1つの動画・画像を配置します。左右、上下、四隅のワイプに対応します。副素材の開始秒や枠への合わせ方を調整できます。副動画は無音で、末尾に達すると最終フレームを表示します。
- 「カット」タブでは映像・元音声のフェードインとフェードアウトを、「テロップ」タブでは文字色とサイズを選べます。「複製」は合成や音量などの設定も引き継ぎます。
- スライダーまたは「1コマ」で再生位置を決め、「分割」で切ります。タイムラインの時刻表示は「分：秒.フレーム」です。30フレームで1秒です。
- 「BGMを選択」で音楽を追加できます。「音付きプレビュー」は360pの確認用動画を作り、ffplayまたはOSのプレーヤーで再生します。
- 「保存」でプロジェクトを `.koma.json` に保存します。素材ファイルは参照先に置いてください。フォルダー構成を保って移動すると相対パスで再開できます。素材の場所が変わったときは、開く際に新しい参照先を指定できます。
- 新規保存はバージョン2形式です。バージョン1のプロジェクトも開けます。移動した副素材も開くときに選び直せます。
- 「PNG保存」で現在のフレームを、選択中の解像度で書き出せます。「ファイル」→「字幕を書き出す（SRT）」で全カットのテロップを字幕ファイルにまとめます。
- 「書き出し」から480p・720p・1080pのMP4を保存できます。画面比率は16:9・9:16・1:1です。カットごとの一時動画は出力先と同じディスクに作り、完了または中止の際に片付けます。

## OS別の実行ファイルをビルド

作成したいOS上で、リポジトリのルートから実行します。ビルド時に PyInstaller を使用します。

```sh
python -m pip install "pyinstaller>=6.17,<7"
python -m PyInstaller --windowed --onedir --name KOMA-Desktop desktop/koma.py
```

Windows と Linux は `dist/KOMA-Desktop/` ディレクトリ全体、macOS は `dist/KOMA-Desktop.app` を配布単位とします。ビルド版には Python と Tk が含まれます。FFmpeg は利用端末に別途導入します。

## テスト

```sh
python -m unittest discover -s desktop -v
```

FFmpeg の結合テストは、カット境界の前後の画素、音声・BGMの周波数、字幕の色・大きさ、2画面の配置、副映像の最終フレーム保持、フェード、PNGと動画の一致、フレーム数、キャンセル時の保存先を検査します。GUIテストはディスプレイが利用できる環境で実行されます。
