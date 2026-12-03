# 卫戍观察台

《明日方舟》卫戍协议的本地观察、对局归档和运营回放工具。桌面观察页支持查看回合、操作、盟约、联防结果和领袖战统计，以及导出回放 JSON 和 PNG 海报。

## 启动

Windows x64 用户解压便携包后双击 `Start.cmd` 即可。源码运行需要 Python 3.11 或以上版本，执行 `py -3 -m pip install Pillow` 后双击「启动观察窗.cmd」。启动监听时 Windows 会申请管理员权限以读取游戏的网络事件。用「打开回放文件」可以直接查看已有 JSON。Android 的权限、使用和构建步骤见 [Android 说明](android/README.md)。

首次安装安卓版可从 [GitHub Releases](https://github.com/wyyd-8/arknights-observer/releases/latest) 下载 `ark-observer-android-kit.zip`，解压后安装观察台和 PCAPdroid。仅查看回放或已装好 PCAPdroid 时，可单独下载 `ark-observer-android.apk`。

## 权限与数据

Windows 在本机监听 IPv4 TCP，从系统连接表识别游戏进程及对应的代理连接，再用卫戍开局或回合消息确认对局。服务器端口自动识别。识别期间短暂缓存的数据仅保存在内存中，确认后从缓冲区补录对局消息。Android 由 PCAPdroid 获取本地 VPN 授权，观察台经系统目录授权读取录制文件。Windows 后台 HTTP 仅绑定回环接口，Android 通过应用内 WebView 展示。

原始录制和本地对局库可能包含账号标识、玩家昵称、时间及阶段消息。常规 JSON 导出包含回放所需的玩家和对局数据。匿名导出用座位号和相对时间表示。海报可能带有玩家署名。对局保存在设备上，分享由用户发起。首次准备回放资源会从固定版本的上游仓库、发行包和其锁定的依赖源下载文件。

## 源码与数据来源

项目原创代码采用 GPL-3.0-only，见 [LICENSE](LICENSE)。干员、装备、敌人和赛季标识映射来自游戏数据。游戏名称、文本及美术属于各自权利人。源码仓库不包含个人录制、导出文件、APK、签名密钥或游戏美术包。

- [Stronghold-Protocol](https://github.com/sganggs/Stronghold-Protocol) 提供开源回放界面组件及版本化数据。具体提交和资源摘要固定在 `operation_replay.py`、`replay_art.py`。
- [ArknightsGameData](https://github.com/Kengxxiao/ArknightsGameData) 提供公开数据，ID 表内记录了来源提交。
- [ArknightsGameResource](https://github.com/yuanyan3060/ArknightsGameResource) 提供可选角色和敌人图像参考。

在 Windows 运行 `py -3 -X utf8 -m unittest discover -q` 可执行使用合成输入的测试。

## 软件更新

观察台启动后会在后台向 GitHub 查询本仓库的最新正式 Release。检查仅发送版本查询请求，离线时仍可使用本地对局。Windows 和 Android 都可在观察台的省略号菜单中点「检查更新」。

- **Windows 便携版**　启动时优先复用可用的 64 位 Python 和 Pillow。缺少任一依赖时，启动器从包内校验并解压专用环境到当前版本的 `runtime` 目录，后续启动直接复用。整个过程可离线完成，无需管理员权限，无需修改 PATH。发现新版后可查看发行说明、下载更新，并在停止监听后重启安装。各版本共用便携目录下的 `captures` 对局库。若需回到已安装的旧版，可退出后台，把 `current.txt` 改为 `versions` 中对应的版本目录名，再启动。
- **Windows 源码版**　发现新版后可从观察台打开发行页。开发者可自行更新 Git 工作区。
- **Android**　下载后校验 APK 的大小、SHA-256、包名、版本及签名。停止监控后，由 Android 系统安装界面确认覆盖升级。

### 准备正式发行

运行 `py -3 tools/prepare_artwork.py` 可以从固定的公开资源版本补齐可选自带干员头像及赛季补充图像。打包时会带上已准备的图像。

Windows 打包脚本首次构建从 python.org 和 PyPI 下载固定版本的 CPython 嵌入包与 Pillow wheel，并核对 SHA-256。缓存放在 `dist/runtime-cache`。上游许可证随两个原始文件分发。构建完毕后，在有 Python 和 Pillow 的 Windows x64 机器上运行 `py -3 tools/test_windows_package.py -v`，可从实际 ZIP 验证环境复用、缺少 Pillow 和离线安装。

在 `release.properties` 更新应用版本和递增的 Android 版本码，提交对应源码。运行 `py -3 tools/package_windows.py` 生成 `dist/ark-observer-windows.zip`。按照 [Android 构建说明](android/README.md) 生成正式签名的 `ark-observer-android.apk`。在相同源码提交上建立 `v主版本.次版本.修订号` 标签，从 PCAPdroid 官方 v2.0.5 发行页下载 APK，运行 `py -3 tools/package_android_kit.py <PCAPdroid的APK路径>`，脚本会核对上游 SHA-256 并生成安卓首次安装包。将 Windows 便携包、独立 APK 及安卓首次安装包上传到正式 GitHub Release。客户端按平台读取 GitHub 提供的文件大小和 SHA-256。只推送源码或发布预发行版不会触发升级。
