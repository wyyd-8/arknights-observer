package org.arkobserver.mobile;

import android.app.*;
import android.content.*;
import android.content.pm.ActivityInfo;
import android.net.Uri;
import android.os.*;
import android.util.Base64;
import android.webkit.*;
import android.widget.*;
import androidx.core.content.FileProvider;
import com.chaquo.python.PyObject;
import org.json.JSONObject;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;

public final class WorkspaceActivity extends CaptureActivity {
    private static final String HOME = "https://observer.invalid/";
    private static final int PICK = 1, SAVE = 2;
    private final ExecutorService tasks = Executors.newSingleThreadExecutor();
    private final java.util.function.BiConsumer<String,String> syncStatus = (data, error) -> {
        if (!error.isEmpty() && !error.equals(this.scanError)) toast("录制同步失败 · " + error);
        this.scanError = error;
    };
    private WebView web;
    private android.window.OnBackInvokedCallback replayBack;
    private PyObject host;
    private volatile boolean visible;
    private String scanError = "";
    private ValueCallback<Uri[]> chooser;
    private File exportFile;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        TextView loading = new TextView(this);
        loading.setGravity(17);
        loading.setText("正在打开手机观察台…");
        setContentView(loading);
        if (state != null && state.getString("export") != null)
            exportFile = new File(new File(getCacheDir(), "shared"), state.getString("export"));
        tasks.execute(() -> {
            try {
                host = DeviceWorkspace.engine(this);
                runOnUiThread(() -> { if (!isDestroyed()) showWorkspace(); });
            } catch (Exception e) { runOnUiThread(() -> loading.setText("观察台启动失败\n" + e.getMessage())); }
        });
    }
    private static boolean allowed(Uri uri) {
        String host = uri.getHost();
        return "https".equals(uri.getScheme()) && uri.getPort() == -1 && host != null &&
            (host.equals("observer.invalid") || host.matches("[0-9a-f]{24}\\.replay\\.invalid"));
    }
    private void showWorkspace() {
        if ((getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0)
            WebView.setWebContentsDebuggingEnabled(true);
        web = new WebView(this);
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setDomStorageEnabled(true);
        web.addJavascriptInterface(new Bridge(), "MobileObserver");
        web.setWebViewClient(new WebViewClient() {
            @Override public void doUpdateVisitedHistory(WebView v, String url, boolean reload) {
                super.doUpdateVisitedHistory(v, url, reload);
                String host = url == null ? null : Uri.parse(url).getHost();
                boolean replay = host != null && host.endsWith(".replay.invalid");
                int orientation = replay ? ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                        : ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED;
                if (getRequestedOrientation() != orientation) setRequestedOrientation(orientation);
                if (Build.VERSION.SDK_INT >= 33) updateReplayBack(replay);
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return !allowed(r.getUrl());
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if (!allowed(u) || !"GET".equals(r.getMethod())) return response(403,"text/plain",new byte[0]);
                String path = u.getEncodedPath() + (u.getEncodedQuery() == null ? "" : "?" + u.getEncodedQuery());
                try {
                    List<PyObject> parts = host.callAttr("request", u.getHost(), path).asList();
                    return response(parts.get(0).toInt(),parts.get(1).toString(),parts.get(2).toJava(byte[].class));
                } catch (Exception e) { return response(500, "text/plain", new byte[0]); }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams args) {
                if (chooser != null) chooser.onReceiveValue(null);
                chooser = cb;
                startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("*/*"), PICK);
                return true;
            }
        });
        web.loadUrl(HOME);
        if (visible) DeviceWorkspace.observe(this, syncStatus);
    }
    private WebResourceResponse response(int code, String mime, byte[] data) {
        return new WebResourceResponse(mime, mime.startsWith("text/") || mime.contains("json") ? "UTF-8" : null,
            code, code == 200 ? "OK" : "Error", Collections.singletonMap("Cache-Control","no-store"),
            new ByteArrayInputStream(data));
    }
    private void toast(String msg) { runOnUiThread(() -> Toast.makeText(this,msg,Toast.LENGTH_LONG).show()); }
    private final class Bridge {
        @JavascriptInterface public String deviceState() { return captureSnapshot(); }
        @JavascriptInterface public void deviceMenu(String action) {
            runOnUiThread(() -> {
                if (onObserverPage() && Arrays.asList("directory","game","open","update","overlay").contains(action))
                    deviceAction(action);
            });
        }
        @JavascriptInterface public void post(int id, String path, String body) {
            if (!path.startsWith("/api/") || body.length() > 64*1024*1024) return;
            if (path.equals("/api/start") || path.equals("/api/stop")) {
                runOnUiThread(() -> {
                    if (!onObserverPage()) { reply(id,403,"application/json","{}".getBytes()); return; }
                    deviceAction(path.equals("/api/start") ? "start" : "stop");
                    reply(id,200,"application/json",captureSnapshot().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                });
                return;
            }
            tasks.execute(() -> {
                int code = 500; String mime = "application/json"; byte[] bytes;
                try {
                    List<PyObject> p = host.callAttr("request","observer.invalid",path,"POST",body).asList();
                    code = p.get(0).toInt(); mime = p.get(1).toString(); bytes = p.get(2).toJava(byte[].class);
                } catch (Exception e) { bytes = "{}".getBytes(); }
                reply(id,code,mime,bytes);
            });
        }
        @JavascriptInterface public void save(String filename, String encoded) {
            runOnUiThread(() -> {
                if (exportFile != null || filename.contains("/") || filename.contains("\\") ||
                        !(filename.endsWith(".png") || filename.endsWith(".json"))) return;
                tasks.execute(() -> {
                    try {
                        File dir = new File(getCacheDir(), "shared");
                        dir.mkdirs();
                        File[] old = dir.listFiles(f -> f.lastModified() < System.currentTimeMillis() - 86400000L);
                        if (old != null) for (File f : old) f.delete();
                        File file = File.createTempFile("export-", filename.endsWith(".png") ? ".png" : ".json", dir);
                        try (OutputStream out = new FileOutputStream(file)) { out.write(Base64.decode(encoded, Base64.DEFAULT)); }
                        runOnUiThread(() -> { if (!isDestroyed()) chooseExport(file,filename); });
                    } catch (Exception e) { toast("导出失败 · " + e.getMessage()); }
                });
            });
        }
    }
    private boolean onObserverPage() {
        return !isDestroyed() && web != null && web.getUrl() != null
                && "observer.invalid".equals(Uri.parse(web.getUrl()).getHost());
    }
    private void reply(int id, int code, String mime, byte[] bytes) {
        String js = "window.mobileReply?.(" + id + "," + code + "," + JSONObject.quote(mime) + "," +
                JSONObject.quote(Base64.encodeToString(bytes,Base64.NO_WRAP)) + ")";
        runOnUiThread(() -> { if (!isDestroyed() && web != null) web.evaluateJavascript(js,null); });
    }
    private void chooseExport(File file, String filename) {
        exportFile = file;
        String mime = filename.endsWith(".png") ? "image/png" : "application/json";
        new AlertDialog.Builder(this).setTitle(filename)
            .setItems(new String[]{"保存到文件","分享"}, (dialog, item) -> {
                if (item == 0) {
                    startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType(mime).putExtra(Intent.EXTRA_TITLE,filename), SAVE);
                } else {
                    Uri uri = FileProvider.getUriForFile(this, getPackageName()+".exports",file,filename);
                    Intent send = new Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM,uri);
                    send.setClipData(ClipData.newRawUri(filename, uri));
                    send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    exportFile = null;
                    startActivity(Intent.createChooser(send, "分享"));
                }
            }).setOnCancelListener(d -> clearExport()).show();
    }
    private void clearExport() { if (exportFile != null) exportFile.delete(); exportFile = null; }
    @Override protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req,res,data);
        Uri uri = res == RESULT_OK && data != null ? data.getData() : null;
        if (req == PICK && chooser != null) {
            chooser.onReceiveValue(uri == null ? null : new Uri[]{uri}); chooser = null;
        } else if (req == SAVE && exportFile != null) {
            if (uri == null) { clearExport(); return; }
            File source = exportFile; exportFile = null;
            tasks.execute(() -> {
                try (InputStream in = new FileInputStream(source); OutputStream out = getContentResolver().openOutputStream(uri,"wt")) {
                    if (out == null) throw new IOException("无法写入目标文件");
                    byte[] buf = new byte[65536]; int n;
                    while ((n = in.read(buf)) != -1) out.write(buf,0,n);
                    toast("已保存");
                } catch (Exception e) { toast("保存失败 · " + e.getMessage()); }
                finally { source.delete(); }
            });
        }
    }
    @android.annotation.TargetApi(33)
    private void updateReplayBack(boolean replay) {
        if (replay) {
            if (replayBack != null) return;
            replayBack = this::leaveReplay;
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, replayBack);
        } else if (replayBack != null) {
            getOnBackInvokedDispatcher().unregisterOnBackInvokedCallback(replayBack);
            replayBack = null;
        }
    }
    private void leaveReplay() {
        // WebView.goBack may skip an observer entry opened via asynchronous navigation.
        web.evaluateJavascript("(() => { const dialog = document.querySelector('dialog[open]'); "
                + "if (dialog) dialog.close(); else if (history.length > 1) history.back(); "
                + "else location.replace(" + JSONObject.quote(HOME) + "); })()", null);
    }
    @Override public void onBackPressed() {
        if (web != null && web.getUrl() != null && !onObserverPage()) leaveReplay();
        else super.onBackPressed();
    }
    @Override protected void onSaveInstanceState(Bundle b) { super.onSaveInstanceState(b); if (exportFile != null) b.putString("export",exportFile.getName()); }
    @Override protected void onResume() {
        super.onResume(); visible = true;
        if (web != null) DeviceWorkspace.observe(this, syncStatus);
    }
    @Override protected void onPause() { visible = false; DeviceWorkspace.unobserve(syncStatus); super.onPause(); }
    @Override protected void onDestroy() { tasks.shutdown(); if (web != null) web.destroy(); super.onDestroy(); }
}
