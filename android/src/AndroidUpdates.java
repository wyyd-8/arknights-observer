package org.arkobserver.mobile;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.provider.Settings;
import android.widget.Toast;
import androidx.core.content.FileProvider;
import org.json.JSONArray;
import org.json.JSONObject;

import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Locale;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import java.util.function.BooleanSupplier;

final class AndroidUpdates {
    private static final String ASSET = "ark-observer-android.apk";
    private static final String REPO = BuildConfig.RELEASE_REPOSITORY;
    private static final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Activity host;
    interface Status { void changed(String label, boolean enabled, boolean available); }
    private final Status status;
    private final BooleanSupplier recording;
    private Release latest;

    static final class Release {
        final String version, url, hash, notes;
        final long size;
        Release(String version, String url, String hash, String notes, long size) {
            this.version = version;
            this.url = url;
            this.hash = hash;
            this.notes = notes;
            this.size = size;
        }
    }

    AndroidUpdates(Activity host, Status status, BooleanSupplier recording) {
        this.host = host;
        this.status = status;
        this.recording = recording;
    }
    void open() { if (latest == null) check(true); else details(); }

    private boolean visible() { return !host.isFinishing() && !host.isDestroyed(); }
    private void label(String value) { status.changed(value, true, latest != null); }
    private void busy(String value) { status.changed(value, false, latest != null); }
    private void message(String value) { Toast.makeText(host, value, Toast.LENGTH_LONG).show(); }
    private void failure(Exception error, boolean notify) {
        host.runOnUiThread(() -> {
            if (!visible()) return;
            label(latest == null ? "检查更新 · 重试" : "查看更新 · "+latest.version);
            if (notify) message("更新失败 · "+error.getMessage());
        });
    }

    static int compareVersions(String a, String b) throws IOException {
        String pattern = "(0|[1-9][0-9]{0,7})(\\.(0|[1-9][0-9]{0,7})){2}";
        if (!a.matches(pattern) || !b.matches(pattern)) throw new IOException("版本号无效");
        String[] x = a.split("\\."), y = b.split("\\.");
        for (int i=0; i<3; i++) {
            int diff = Integer.compare(Integer.parseInt(x[i]), Integer.parseInt(y[i]));
            if (diff != 0) return diff;
        }
        return 0;
    }

    static Release parse(JSONObject row) throws Exception {
        String tag = row.getString("tag_name");
        if (row.getBoolean("draft") || row.getBoolean("prerelease") || !tag.startsWith("v")) return null;
        String version = tag.substring(1);
        if (compareVersions(version, BuildConfig.VERSION_NAME) <= 0) return null;
        JSONArray list = row.getJSONArray("assets");
        for (int i=0; i<list.length(); i++) {
            JSONObject asset = list.getJSONObject(i);
            if (!ASSET.equals(asset.getString("name"))) continue;
            String url = "https://github.com/"+REPO+"/releases/download/"+tag+"/"+ASSET;
            String hash = asset.optString("digest");
            long size = asset.getLong("size");
            if (!url.equals(asset.getString("browser_download_url")) || !hash.matches("sha256:[0-9a-f]{64}")
                    || size <= 0 || size > 1_000_000_000L) throw new IOException("APK 校验信息无效");
            return new Release(version, url, hash.substring(7), row.optString("body"), size);
        }
        return null;
    }

    private static HttpURLConnection connect(String address) throws IOException {
        HttpURLConnection conn = (HttpURLConnection)new URL(address).openConnection();
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(30000);
        conn.setRequestProperty("User-Agent","ArknightsObserver/"+BuildConfig.VERSION_NAME);
        return conn;
    }
    void check(boolean manual) {
        busy("正在检查更新…");
        worker.execute(() -> {
            try {
                HttpURLConnection conn = connect("https://api.github.com/repos/"+REPO+"/releases/latest");
                Release result = null;
                try {
                    if (conn.getResponseCode() != 404) {
                        try (InputStream input = conn.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                            byte[] buf = new byte[8192];
                            int n;
                            while ((n=input.read(buf)) != -1) {
                                if (out.size()+n>2_000_000) throw new IOException("发行信息过大");
                                out.write(buf,0,n);
                            }
                            result = parse(new JSONObject(out.toString("UTF-8")));
                        }
                    }
                } finally { conn.disconnect(); }
                final Release found = result;
                host.runOnUiThread(() -> {
                    if (!visible()) return;
                    latest = found;
                    label(found == null ? "检查更新 · v"+BuildConfig.VERSION_NAME : "发现新版 · v"+found.version);
                    if (manual) {
                        if (found != null) details();
                        else message("当前没有可用更新");
                    }
                });
            } catch (Exception e) { failure(e,manual); }
        });
    }

    private File apk(Release r) { return new File(new File(host.getCacheDir(),"updates"), r.hash+".apk"); }
    private void details() {
        Release r = latest;
        boolean downloaded = apk(r).isFile();
        String text = String.format(Locale.CHINA,"v%s → v%s · %.1f MiB\n\n%s",
                BuildConfig.VERSION_NAME, r.version, r.size/1048576d, r.notes);
        new AlertDialog.Builder(host).setTitle("软件更新").setMessage(text)
                .setNegativeButton("关闭",null)
                .setPositiveButton(downloaded ? "安装更新" : "下载更新",(d,w)-> prepare(r)).show();
    }

    static void copyVerified(InputStream src, OutputStream dst, Release r) throws Exception {
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        byte[] buf = new byte[128*1024];
        int n;
        long total=0;
        while ((n=src.read(buf)) != -1) {
            total+=n;
            if (total>r.size) throw new IOException("下载大小不符");
            sha.update(buf,0,n);
            if (dst != null) dst.write(buf,0,n);
        }
        StringBuilder hex=new StringBuilder();
        for(byte b:sha.digest()) hex.append(String.format(Locale.ROOT,"%02x",(int)b&255));
        if(total!=r.size || !hex.toString().equals(r.hash)) throw new IOException("APK 下载校验失败");
    }

    private void prepare(Release r) {
        busy(apk(r).isFile() ? "正在校验更新包…" : "正在下载更新包…");
        worker.execute(() -> {
            try {
                File dest=apk(r);
                if (dest.isFile()) {
                    try (InputStream in=new FileInputStream(dest)) { copyVerified(in,null,r); }
                    catch (IOException e) { Files.delete(dest.toPath()); throw e; }
                } else {
                    Files.createDirectories(dest.getParentFile().toPath());
                    File temp=File.createTempFile("download-", ".part", dest.getParentFile());
                    try {
                        HttpURLConnection conn=connect(r.url);
                        try (InputStream in=conn.getInputStream(); OutputStream out=new FileOutputStream(temp)) {
                            copyVerified(in,out,r);
                        } finally { conn.disconnect(); }
                        Files.move(temp.toPath(),dest.toPath(),StandardCopyOption.ATOMIC_MOVE);
                    } finally { Files.deleteIfExists(temp.toPath()); }
                }
                PackageManager pm=host.getPackageManager();
                PackageInfo installed=pm.getPackageInfo(host.getPackageName(), PackageManager.GET_SIGNING_CERTIFICATES);
                PackageInfo next=pm.getPackageArchiveInfo(dest.toString(), PackageManager.GET_SIGNING_CERTIFICATES);
                if(next==null || !installed.packageName.equals(next.packageName) || !r.version.equals(next.versionName)
                        || next.getLongVersionCode()<=installed.getLongVersionCode())
                    throw new IOException("安装包的应用或版本不匹配");
                if(next.signingInfo==null || !Arrays.equals(installed.signingInfo.getApkContentsSigners(),
                        next.signingInfo.getApkContentsSigners())) throw new IOException("与当前安装的签名不同，无法覆盖升级");
                host.runOnUiThread(()->{
                    if(!visible()) return;
                    label("安装更新 · v"+r.version);
                    if(host.isFinishing() || !host.hasWindowFocus() || recording.getAsBoolean()) {
                        message("下载完成，回到观察台并停止监听后可安装");
                        return;
                    }
                    try {
                        if(!pm.canRequestPackageInstalls()) {
                            message("允许此应用安装后，返回点「安装更新」");
                            host.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                    Uri.parse("package:"+host.getPackageName())));
                        } else {
                            Uri uri=FileProvider.getUriForFile(host,host.getPackageName()+".exports",dest);
                            host.startActivity(new Intent(Intent.ACTION_VIEW).setDataAndType(uri,"application/vnd.android.package-archive")
                                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
                        }
                    } catch (RuntimeException e) { message("无法打开安装界面 · "+e.getMessage()); }
                });
            } catch(Exception e) { failure(e,true); }
        });
    }
}
