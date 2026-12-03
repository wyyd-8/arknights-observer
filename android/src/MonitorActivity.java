package org.arkobserver.mobile;

import android.app.*;
import android.content.*;
import android.net.Uri;
import android.os.Bundle;
import android.provider.DocumentsContract;
import android.view.*;
import android.widget.*;
import java.util.*;
import java.text.SimpleDateFormat;

public final class MonitorActivity extends Activity {
    private static final String ENGINE = "com.emanuelef.remote_capture";
    private static final String[] PACKAGES = {"com.hypergryph.arknights", "com.hypergryph.arknights.bilibili"};
    private static final int START = 1, STOP = 2, STATUS = 3, TREE = 4;
    private SharedPreferences prefs;
    private LinearLayout panel;
    private TextView status, stats, file;
    private Button toggle, refresh;
    private Button directory;
    private Spinner games;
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
        ScrollView scroll = new ScrollView(this);
        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(24), dp(28), dp(24), dp(24));
        panel.setBackgroundColor(0xff142023);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(0xff142023);
        scroll.addView(panel, new android.widget.FrameLayout.LayoutParams(
            Math.min(getResources().getDisplayMetrics().widthPixels, dp(560)),
            ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP | Gravity.CENTER_HORIZONTAL));
        setContentView(scroll);
        label("卫戍协议 · 观察台", 26);
        status = label("", 20);
        games = new Spinner(this);
        ArrayList<String> names = new ArrayList<>();
        for (String pkg : PACKAGES) {
            if (getPackageManager().getLaunchIntentForPackage(pkg) != null) {
                installed.add(pkg);
                names.add(pkg.endsWith("bilibili") ? "明日方舟 · B 服" : "明日方舟 · 官服");
            }
        }
        if (names.isEmpty()) names.add("未找到已安装的明日方舟");
        games.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, names));
        panel.addView(games);
        games.setSelection(Math.max(0, installed.indexOf(prefs.getString("game", ""))));
        toggle = button("", v -> control(active() ? STOP : START));
        button("打开明日方舟", v -> {
            if (installed.isEmpty()) return;
            Intent intent = getPackageManager().getLaunchIntentForPackage(selected());
            if (intent != null) startActivity(intent);
        }).setEnabled(!installed.isEmpty());
        stats = label("", 16);
        refresh = button("更新收发统计", v -> control(STATUS));
        button("对局记录与运营回放", v -> startActivity(new Intent(this, WorkspaceActivity.class)));
        directory = button("", v -> {
            Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                .putExtra(DocumentsContract.EXTRA_INITIAL_URI, DocumentsContract.buildDocumentUri(
                    "com.android.externalstorage.documents","primary:Download/PCAPdroid"));
            startActivityForResult(pick, TREE);
        });
        file = label("", 14);
        Button updates = button("检查更新", null);
        new AndroidUpdates(this, updates, () -> pending != 0 || active()).check(false);
        refreshView();
        checkOnResume = true;
    }
    private String selected() { return installed.get(games.getSelectedItemPosition()); }
    private boolean active() { return prefs.getBoolean("active", false); }
    private int dp(int n) { return Math.round(getResources().getDisplayMetrics().density * n); }
    private TextView label(String text, int size) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(size);
        view.setPadding(0, dp(8), 0, dp(8));
        panel.addView(view);
        return view;
    }
    private Button button(String text, View.OnClickListener click) {
        Button view = new Button(this);
        view.setText(text);
        view.setAllCaps(false);
        view.setOnClickListener(click);
        panel.addView(view);
        return view;
    }
    private void refreshView() {
        boolean active = active();
        toggle.setText(active ? "停止监控" : "开始监控");
        toggle.setEnabled(pending == 0 && (active || !installed.isEmpty()));
        games.setEnabled(!active && pending == 0);
        refresh.setEnabled(active && pending == 0);
        directory.setText(prefs.contains("tree") ? "更换录制目录" : "连接录制目录 · Download/PCAPdroid");
        status.setText(pending != 0 ? "等待采集服务响应…" : prefs.getString("message", "未开始监控"));
        status.setTextColor(0xff85e6ca);
        stats.setText(prefs.getString("stats", "尚无收发统计"));
        String name = prefs.getString("file", "");
        file.setText(name.isEmpty() ? "首次开始时，请按提示允许 PCAPdroid 使用本地 VPN。" :
            "录制文件\nDownload/PCAPdroid/" + name);
    }
    private void control(int request) {
        if (pending != 0) return;
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setClassName(ENGINE, ENGINE + ".activities.CaptureCtrl");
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
            refreshView();
            new AlertDialog.Builder(this).setMessage("请先安装 PCAPdroid，再开始监控。")
                .setNegativeButton("关闭", null).setPositiveButton("打开官方下载页", (d,w) ->
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://github.com/emanuele-f/PCAPdroid/releases")))).show();
        }
    }
    @Override public void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putInt("pending", pending);
        state.putString("name", proposedName);
    }
    @Override protected void onRestart() { super.onRestart(); checkOnResume = pending == 0; }
    @Override protected void onResume() {
        super.onResume();
        if (pending == 0 && active() && (checkOnResume || prefs.getBoolean("recheck", false))) {
            checkOnResume = false;
            prefs.edit().remove("recheck").apply();
            control(STATUS);
        }
    }
    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == TREE) {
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
            edit.putBoolean("active", true).putString("message", "监控中")
                .putString("file", proposedName).putString("game", selected()).putString("stats", "等待游戏流量");
        } else {
            boolean running = request == STATUS && data != null && data.getBooleanExtra("running", false);
            edit.putBoolean("active", running).putString("message", running ? "监控中" : "监控已停止");
            if (data != null && data.hasExtra("pkts_sent")) {
                edit.putString("stats", String.format(Locale.CHINA, "发送 %,d 包　接收 %,d 包\n已录 %.1f KiB",
                    data.getIntExtra("pkts_sent", 0), data.getIntExtra("pkts_rcvd", 0),
                    data.getLongExtra("bytes_dumped", 0) / 1024.0));
            }
        }
        edit.apply();
        refreshView();
    }
}
