# 卫戍观察台 · Android

支持 Android 10 及以上的 64 位设备（ARM64、x86_64）。在 MuMu Android 15 官服验证。采集使用[官方 PCAPdroid](https://github.com/emanuele-f/PCAPdroid/releases/tag/v2.0.5) 的本地 VPN，解析、存档、观察台、3D 运营回放和海报均在设备内运行。

1. 从[正式发行页](https://github.com/wyyd-8/arknights-observer/releases/latest) 分别下载并安装 `ark-observer-android.apk` 和 `PCAPdroid_v2.0.5.apk`。仅看回放时可单独安装观察台 APK。打开应用即进入观察台，点击顶部「启动监听」，按系统提示授权。只装了官服或 B 服时会直接使用；两者都安装时，首次启动监听会请你选择。
2. 首次成功启动录制后，观察台会打开系统目录选择器。选择 **Download/PCAPdroid** 并允许读取。已授权过该目录的设备可直接沿用。
3. 首次点「启动监听」时，系统会打开悬浮窗权限设置。允许「卫戍观察台」显示在其他应用的上层，返回后继续启动录制。跳过授权也可以录制。省略号中的「禁用悬浮窗」或「启用悬浮窗」会记住选择，监听期间也可切换。
   从省略号点「打开明日方舟」。悬浮窗开启时会在后台同步当前录制，显示回合和敌情，联防按漏怪玩家分组。点标题栏收起或展开，拖动标题栏可贴边，滑动明细可查看更多。关闭悬浮窗后，返回观察台会补齐后台期间的记录。
4. 从对局记录打开运营回放，或用「打开回放文件」读取别人分享的 JSON。横屏回放可收起时间线，系统返回键可退回观察台。
5. 在观察台中导出普通或匿名 JSON，也可以为符合条件的对局导出三类海报。在弹窗中选「保存到文件」或「分享」。匿名 JSON 使用座位号和相对时间。海报沿用桌面版的玩家署名。
6. 在观察台顶部点「停止监听」结束 VPN。原始 PCAP 保存在录制目录，可能包含账号标识。对局档案保存在应用私有 SQLite 中。删除档案后，同一原始文件再次扫描时会保留删除结果。

当前应用版本显示在「观察台」标题旁。录制期间缺少目录权限时，可在观察台点「授权读取目录」恢复同步。同时安装官服和 B 服时，可在停止监听后从省略号菜单切换游戏服。原型录制的 `ark-日期-时间-序号.pcap` 也会自动识别。需要在电脑打开时，可直接传手机导出的 JSON。

安卓观察台会检查游戏 TCP 连接中的开局和回合消息，确认卫戍连接后回读这条连接先前录下的数据。断线重连后会重新识别，服务器端口可以变化。

## 构建

需要 JDK 17、Gradle 9.3.1、Android SDK Platform 36 和 Build Tools 36、Python 3.13（供 Chaquopy 使用），以及 `py -3` 或 `python3` 可用的 Python 3.11 或以上（打包素材）。在项目根目录运行 `./android/build.ps1 -Sdk <SDK目录> -Jdk <JDK目录> -Gradle <gradle.bat路径>`，生成本地调试签名 APK。

发布正式版时，通过环境变量 `ARK_SIGNING_STORE`、`ARK_SIGNING_ALIAS`、`ARK_SIGNING_STORE_PASSWORD` 和 `ARK_SIGNING_KEY_PASSWORD` 指定发布密钥库的绝对路径、别名和密码，再使用相同命令附加 `-Release`。产物为 `build/ark-observer-android.apk`。后续正式版须使用相同签名，系统才可保留应用内的对局并覆盖升级。调试签名和正式签名不同，切换前请先导出需要保留的对局。

构建时复用桌面已固定版本的上游组件与素材缓存，首次构建会补齐赛季地图、棋子、敌人等所需素材。运行时从 APK 安装到应用私有目录。Android WebView 从应用内读取页面和数据，没有对外监听的 HTTP 服务。录制通过 PCAPdroid 的[公开接口](https://github.com/emanuele-f/PCAPdroid/blob/v2.0.5/docs/app_api.md) 完成。
