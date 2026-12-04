package org.arkobserver.mobile;

import android.app.*;
import android.content.*;
import android.net.Uri;
import android.os.Bundle;
import android.provider.DocumentsContract;
import android.provider.Settings;
import org.json.JSONObject;
import org.json.JSONException;
import android.widget.*;
import java.util.*;
import java.text.SimpleDateFormat;

abstract class CaptureActivity extends Activity {
    private static final String UPSTREAM_ENGINE = "com.emanuelef.remote_capture";
    private static final String OBSERVER_ENGINE = "org.arkobserver.pcapdroid";
    private static final String[] PACKAGES = {"com.hypergryph.arknights", "com.hypergryph.arknights.bilibili"};
    private static final int START = 101, STOP = 102, STATUS = 103, TREE = 104;
    private static final int OVERLAY_START = 105, OVERLAY_MENU = 106;
    private SharedPreferences prefs;
    private AndroidUpdates updates;
    private String updateLabel = "检查更新";
    private boolean updateEnabled, updateAvailable;
    private volatile String snapshot = "{}";
    private final ArrayList<String> installed = new ArrayList<>();
    private int pending;
    private boolean checkOnResume;
    private String proposedName;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("monitor", 0);
        if (state != null) {
            pending = state.getInt("pending");
            proposedName = state.getString("name");
        }
        for (String pkg : PACKAGES) {
            if (getPackageManager().getLaunchIntentForPackage(pkg) != null) installed.add(pkg);
        }
        updates = new AndroidUpdates(this, (label, enabled, available) -> {
            updateLabel = label;
            updateEnabled = enabled;
            updateAvailable = available;
            refreshView();
        }, () -> pending != 0 || active());
        updates.check(false);
        checkOnResume = true;
        refreshView();
    }

    private boolean active() { return prefs.getBoolean("active", false); }
    private String selected() {
        String saved = prefs.getString("game", "");
        return installed.contains(saved) ? saved : installed.isEmpty() ? "" : installed.get(0);
    }
    private String gameName(String pkg) { return pkg.endsWith("bilibili") ? "B 服" : "官服"; }
    final String captureSnapshot() { return snapshot; }

    private void refreshView() {
        boolean active = active();
        String state = pending == START || pending == OVERLAY_START ? "starting" : pending == STOP ? "stopping" : active ? "running" : "idle";
        String message = prefs.getString("message", "监听未启动");
        if (pending == OVERLAY_START) message = "等待悬浮窗授权";
        else if (pending == START) message = "等待采集授权";
        else if (pending == STOP) message = "正在停止监听";
        else if (active && !prefs.contains("tree")) message = "录制中";
        else if (!active && installed.isEmpty()) message = "未找到已安装的明日方舟";
        try {
            snapshot = new JSONObject().put("state",state).put("message",message)
                    .put("pending",pending != 0).put("games",installed.size())
                    .put("game",gameName(selected())).put("directory",prefs.contains("tree"))
                    .put("version",BuildConfig.VERSION_NAME)
                    .put("overlayEnabled",overlayEnabled())
                    .put("updateLabel",updateLabel).put("updateEnabled",updateEnabled)
                    .put("updateAvailable",updateAvailable).toString();
        } catch (JSONException e) { throw new IllegalStateException(e); }
    }

    private void chooseGame(boolean startAfter) {
        if (pending != 0 || active() || installed.isEmpty()) return;
        String[] names = new String[installed.size()];
        for (int i=0; i<names.length; i++) names[i] = gameName(installed.get(i));
        new AlertDialog.Builder(this).setTitle("选择游戏服").setSingleChoiceItems(names,
                installed.indexOf(selected()), (dialog, index) -> {
                    prefs.edit().putString("game", installed.get(index)).apply();
                    dialog.dismiss();
                    refreshView();
                    if (startAfter) startCapture();
                }).setNegativeButton("取消", null).show();
    }

    private void directory() {
        if (pending != 0) return;
        Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                .putExtra(DocumentsContract.EXTRA_INITIAL_URI, DocumentsContract.buildDocumentUri(
                        "com.android.externalstorage.documents","primary:Download/PCAPdroid"));
        pending = TREE;
        refreshView();
        try { startActivityForResult(pick, TREE); }
        catch (ActivityNotFoundException e) {
            pending = 0;
            refreshView();
            Toast.makeText(this,"无法打开系统目录选择器",Toast.LENGTH_LONG).show();
        }
    }

    final void deviceAction(String action) {
        switch (action) {
            case "start":
                if (active() || pending != 0 || installed.isEmpty()) return;
                if (installed.size() > 1 && !installed.contains(prefs.getString("game",""))) chooseGame(true);
                else startCapture();
                break;
            case "overlay":
                if (pending != 0) break;
                if (overlayEnabled()) {
                    prefs.edit().putBoolean("overlayDisabled",true).apply();
                } else if (!Settings.canDrawOverlays(this)) {
                    requestOverlay(OVERLAY_MENU);
                    break;
                } else prefs.edit().putBoolean("overlayDisabled",false).apply();
                updateOverlayService();
                refreshView();
                break;
            case "stop": if (active()) control(STOP); break;
            case "directory": if (active() && !prefs.contains("tree")) directory(); break;
            case "game": chooseGame(false); break;
            case "open":
                Intent intent = getPackageManager().getLaunchIntentForPackage(selected());
                if (intent != null) startActivity(intent);
                break;
            case "update": if (updateEnabled) updates.open(); break;
        }
    }

    private boolean overlayEnabled() {
        return !prefs.getBoolean("overlayDisabled",false)
                && (!prefs.getBoolean("overlayAsked",false) || Settings.canDrawOverlays(this));
    }

    private void startCapture() {
        if (!prefs.getBoolean("overlayDisabled",false) && !prefs.getBoolean("overlayAsked",false)
                && !Settings.canDrawOverlays(this)) requestOverlay(OVERLAY_START);
        else control(START);
    }

    private void requestOverlay(int request) {
        prefs.edit().putBoolean("overlayAsked",true).apply();
        pending = request;
        refreshView();
        try {
            startActivityForResult(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:" + getPackageName())),request);
        } catch (ActivityNotFoundException e) {
            pending = 0;
            Toast.makeText(this,"请在系统设置中允许卫戍观察台显示悬浮窗",Toast.LENGTH_LONG).show();
            if (request == OVERLAY_START) control(START); else refreshView();
        }
    }

    private void updateOverlayService() {
        Intent service = new Intent(this,EnemyOverlayService.class);
        if (EnemyOverlayService.wanted(this)) startForegroundService(service);
        else stopService(service);
    }

    private void control(int request) {
        if (pending != 0) return;
        Intent intent = new Intent(Intent.ACTION_VIEW);
        String engine = prefs.getString("engine", UPSTREAM_ENGINE);
        if (request == START) {
            engine = getPackageManager().getLaunchIntentForPackage(OBSERVER_ENGINE) != null
                    ? OBSERVER_ENGINE : UPSTREAM_ENGINE;
            prefs.edit().putString("engine", engine).apply();
        }
        intent.setClassName(engine, UPSTREAM_ENGINE + ".activities.CaptureCtrl");
        if (request == START) {
            proposedName = "ark-" + new SimpleDateFormat("yyyyMMdd-HHmmss-SSS", Locale.ROOT).format(new Date()) + ".pcap";
            intent.putExtra("action", "start");
            intent.putExtra("app_filter", selected());
            intent.putExtra("pcap_dump_mode", "pcap_file");
            intent.putExtra("pcap_name", proposedName);
            intent.putExtra("ip_mode", "both");
            intent.putExtra("block_quic", "never");
            for (String key : new String[]{"root_capture","tls_decryption","socks5_enabled","auto_block_private_dns","pcapng_format","dump_extensions"})
                intent.putExtra(key, false);
            intent.putExtra("snaplen", 65535);
            intent.putExtra("full_payload", true);
            intent.putExtra("broadcast_receiver", StoppedReceiver.class.getName());
        } else intent.putExtra("action", request == STOP ? "stop" : "get_status");
        pending = request;
        refreshView();
        try {
            startActivityForResult(intent, request);
        } catch (ActivityNotFoundException e) {
            pending = 0;
            if (request != START) {
                prefs.edit().putBoolean("active", false).putString("message", "采集器已卸载").apply();
                updateOverlayService();
            }
            refreshView();
            new AlertDialog.Builder(this).setMessage("请先安装 PCAPdroid，再开始监控。")
                .setNegativeButton("关闭", null).setPositiveButton("打开下载页", (d,w) ->
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://github.com/" + BuildConfig.RELEASE_REPOSITORY + "/releases/latest")))).show();
        }
    }
    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putInt("pending", pending);
        state.putString("name", proposedName);
    }
    @Override protected void onRestart() { super.onRestart(); checkOnResume = pending == 0; }
    @Override protected void onResume() {
        super.onResume();
        refreshView();
        String old = prefs.getString("tree", "");
        if (!old.isEmpty() && getContentResolver().getPersistedUriPermissions().stream()
                .noneMatch(grant -> grant.isReadPermission() && old.equals(grant.getUri().toString()))) {
            prefs.edit().remove("tree").apply();
            refreshView();
        }
        if (pending == 0 && active() && checkOnResume) {
            checkOnResume = false;
            control(STATUS);
        }
    }
    @Override protected void onPostResume() {
        super.onPostResume();
        if (pending == 0) updateOverlayService();
    }
    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == OVERLAY_START || request == OVERLAY_MENU) {
            pending = 0;
            prefs.edit().putBoolean("overlayDisabled",!Settings.canDrawOverlays(this)).apply();
            refreshView();
            if (request == OVERLAY_START) control(START);
            return;
        }
        if (request < START || request > TREE) return;
        if (request == TREE) {
            pending = 0;
            if (result == RESULT_OK && data != null && data.getData() != null) {
                Uri tree = data.getData();
                try {
                    getContentResolver().takePersistableUriPermission(tree, Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    String old = prefs.getString("tree", "");
                    prefs.edit().putString("tree", tree.toString()).apply();
                    if (!old.isEmpty() && !old.equals(tree.toString()))
                        getContentResolver().releasePersistableUriPermission(Uri.parse(old), Intent.FLAG_GRANT_READ_URI_PERMISSION);
                } catch (SecurityException e) { Toast.makeText(this,"无法保留目录读取权限",Toast.LENGTH_LONG).show(); }
            }
            refreshView();
            return;
        }
        pending = 0;
        checkOnResume = false;
        SharedPreferences.Editor edit = prefs.edit();
        if (result != RESULT_OK) {
            edit.putString("message", request == START ? "未启动监控 · 请求已取消或启动失败" : "采集服务未确认操作");
        } else if (request == START) {
            edit.remove("recheck").putBoolean("active", true).putString("message", "监控中")
                .putString("file", proposedName).putString("game", selected());
        } else {
            boolean running = request == STATUS && data != null && data.getBooleanExtra("running", false);
            edit.remove("recheck").putBoolean("active", running).putString("message", running ? "监控中" : "监控已停止");
        }
        edit.apply();
        refreshView();
        if (request == START && result == RESULT_OK && !prefs.contains("tree")) directory();
    }
}
