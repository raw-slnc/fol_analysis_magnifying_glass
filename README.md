# FOL analysis magnifying glass

FOL analysis magnifying glass is a QGIS plugin that estimates, on the map, how much water gathers at any spot in a forest: put the magnifying glass on a spot, and it tells the water that crosses a measuring band there (peak, mean and total), from a DEM and a design storm.

![QGIS](https://img.shields.io/badge/QGIS-3.44%2B%20%2F%204.x-green)
![Version](https://img.shields.io/badge/version-0.1.0-blue)

[日本語はこちら](#日本語)

---

## English

In planning spur roads and machine trails in a forest, the water running down to a road decides the size of the water catches on its upper side and where cross drains go. This plugin gives that water for any spot on the slope, as the glass is moved over the map.

### Features

- **A glass on the map**: a magnifying glass over QGIS's main map; its cross is the spot measured. It can show the map as it is, or magnified ×2 / ×4
- **Measuring band**: the water is measured where it crosses a band of a chosen width. The band follows the contour through the spot, bending with it, or lies on a chosen road line (Road network)
- **Values**: peak, mean and total flow for the design storm, the catchment area and the time of concentration, and the share of the cell where the most water gathers (A ÷ B)
- **Hollows that hinder the flow**: the water is let through the hollows of the DEM, as it gets through by ways the DEM does not show; the number of hollows it passes and the water passing them (included in the values) are shown
- **Records**: measured spots are recorded in a GeoPackage, one layer per road line or per kind, and looked back at one by one in the Records tab
- **Export**: the records of a layer as a PDF of cards (three spots a sheet), and a print layout with a map of all the spots and their catchments
- **For FOL users**: the layers of an analysis of Forestry Operations Lite can be chosen as they are; the DEM and the rain settings of that analysis are used
- **A glass only for looking**: from the Raster menu, the glass shows the map magnified, without measuring
- **English / Japanese** user interface, switched with a button

### Requirements

- QGIS 3.44 or later (QGIS 4.x supported)
- A DEM (a one-band raster of heights) in a projected coordinate system in metres

### Installation

#### From ZIP

1. Download the ZIP file of a release
2. In QGIS, open *Plugins → Manage and Install Plugins… → Install from ZIP*
3. Select the ZIP file and install

The plugin appears in the *Raster* menu and on the *Raster* toolbar.

### Basic workflow

1. Open the plugin from the *Raster* menu or toolbar; the status window and the glass appear
2. Choose the DEM in the *Terrain* list and press *Pending* at its right (processing it takes from a few seconds to a few tens of seconds)
3. Set the rain on the *Settings* tab, and the measuring width on the *Measure* tab
4. Put the cross of the glass on the spot, and press *Measure*
5. Choose the GeoPackage and the layer, and press *Record* to keep the spot

The manual (the *manual* link at the top right of the window) explains each item.

### Notes

- The values are **estimates** from the DEM and the design storm, and depend on the fineness of the DEM. Where a pond, or a fill without a culvert, really holds the water back upstream, the values are high by what comes from above it
- The terrain is taken only from the DEM: choose a ground model (DTM), not a surface model (DSM)

### Disclaimer

- The plugin is provided without warranty; the author takes no responsibility for any result of its use

### Support

If you find this plugin useful, your support is appreciated.
https://paypal.me/rawslnc

### License

GNU General Public License v2 or later. See [LICENSE](LICENSE).

### Author

Hideharu Masai

---

## 日本語

FOL analysis magnifying glass は、山林において任意の地点にあつまる水量を地図の上で推定する QGIS プラグインです。地形レンズを地点に合わせると、その地点の水量計測帯を越える水の量（ピーク・平均・総量）を、DEM と設計の降雨から推測します。

路網を計画するとき、道に流れてくる水の量は、山側に設ける水受けの大きさや横断排水の位置を決める手がかりになります。このプラグインは、レンズを地図の上で動かしながら、斜面の任意の地点でその量を出します。

### 主な機能

- **地図の上のレンズ**：QGIS のメイン地図の上にレンズを出し、その十字の地点を測る。地図をそのまま映すほか、×2・×4 に拡大して映せる
- **水量計測帯**：決めた幅の帯を越える水を測る。帯は地点を通る等高線に沿って曲がるか、選んだ路網の線の上に沿う（路網）
- **値**：設計の降雨でのピーク・平均・総量、集水面積と到達時間、最も水が集まるセルの割合（A÷B）
- **流量を妨げる窪地**：窪地は DEM に見えない経路で水が抜けるものとして通過させ、その数と、通過して来る水の量（値に含む）を示す
- **記録**：測った地点を GeoPackage に記録する（路線ごと・種類ごとにレイヤー）。「記録」タブで1点ずつ見返せる
- **エクスポート**：レイヤーの記録を、カードの PDF（1枚に3点）と、全点とその集水範囲の地図の印刷レイアウトにする
- **FOL を使っている場合**：Forestry Operations Lite の解析のレイヤーをそのまま選べる。その解析の DEM と降雨の設定を使う
- **見るだけのレンズ**：ラスタメニューから、計測なしで地図を拡大して見るレンズを出せる
- **英語／日本語**の画面。ボタンで切り替え

### 動作環境

- QGIS 3.44 以降（QGIS 4.x に対応）
- DEM（標高の1バンドのラスタ）。メートル単位の投影座標系のもの

### インストール

#### ZIP から

1. リリースの ZIP ファイルをダウンロード
2. QGIS で「プラグイン → プラグインの管理とインストール… → ZIP からインストール」を開く
3. ZIP ファイルを選んでインストール

プラグインは「ラスタ」メニューと「ラスタ」ツールバーに入ります。

### 基本の流れ

1. 「ラスタ」メニューかツールバーからプラグインを開く。ステータスの窓とレンズが出る
2. 「地形」の一覧で DEM を選び、右の「未処理」を押す（処理に数秒〜数十秒かかる）
3. 「設定」タブで降雨を、「計測」タブで水量計測幅を決める
4. レンズの十字を地点に合わせ、「計測」を押す
5. GeoPackage とレイヤーを選び、「記録」で地点を残す

各項目の説明は、窓の右上の「manual」から開くマニュアルにあります。

### 注意

- 値は DEM と設計の降雨から出す**推定**で、DEM の細かさに左右されます。上流に池や、暗渠の無い盛土のように本当に水を止める所があれば、その上の分だけ値は多めに出ます
- 地形は DEM だけから取ります。地表面の DTM を選んでください（DSM ではなく）

### 免責事項

- このプラグインは無保証です。使用によって生じた結果について、作者は責任を負いません

### サポート

開発を応援していただけると嬉しいです。
https://paypal.me/rawslnc

### ライセンス

GNU General Public License v2 以降。[LICENSE](LICENSE) をご覧ください。

### 作者

Hideharu Masai
