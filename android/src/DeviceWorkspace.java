package org.arkobserver.mobile;

import android.content.*;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.DocumentsContract;
import com.chaquo.python.*;
import com.chaquo.python.android.AndroidPlatform;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.BiConsumer;
import java.util.zip.*;

final class DeviceWorkspace {
    // Both the activity and the floating window share one PCAP cursor on one worker.
    private static final DeviceWorkspace shared = new DeviceWorkspace();
    private static final ScheduledExecutorService scanner = Executors.newSingleThreadScheduledExecutor();
    private static final Set<BiConsumer<String,String>> listeners = new CopyOnWriteArraySet<>();
    private static ScheduledFuture<?> polling;

    static synchronized void observe(Context context, BiConsumer<String,String> listener) {
        listeners.add(listener);
        if (polling != null) return;
        Context app = context.getApplicationContext();
        polling = scanner.scheduleWithFixedDelay(() -> {
            String data = "{}", error = "";
            try {
                shared.sync(app);
                data = engine(app).callAttr("overlay_json").toString();
            } catch (Exception e) { error = String.valueOf(e.getMessage()); }
            for (BiConsumer<String,String> callback : listeners) callback.accept(data, error);
        }, 0, 1, TimeUnit.SECONDS);
    }

    static synchronized void unobserve(BiConsumer<String,String> listener) {
        listeners.remove(listener);
        if (listeners.isEmpty() && polling != null) {
            polling.cancel(false);
            polling = null;
        }
    }
    private static PyObject host;
    private final Map<String, Long> synced = new HashMap<>();

    static synchronized PyObject engine(Context app) throws IOException {
        if (host == null) {
            File code = unpack(app, "workspace"), art = unpack(app, "replay-assets");
            if (!Python.isStarted()) Python.start(new AndroidPlatform(app.getApplicationContext()));
            PyObject module = Python.getInstance().getModule("mobile_host");
            module.callAttr("init", app.getFilesDir().toString(), code.toString(), art.toString());
            host = module;
        }
        return host;
    }

    private static File unpack(Context app, String group) throws IOException {
        String id;
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(app.getAssets().open(group + ".sha256")))) {
            id = reader.readLine();
        }
        File dir = new File(app.getFilesDir(), group + "-" + id);
        File ready = new File(dir, ".installed");
        if (ready.isFile()) return dir;
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("无法创建资源目录");
        String prefix = dir.getCanonicalPath() + File.separator;
        try (ZipInputStream zip = new ZipInputStream(new BufferedInputStream(app.getAssets().open(group + ".zip")))) {
            ZipEntry entry;
            byte[] buf = new byte[65536];
            while ((entry = zip.getNextEntry()) != null) {
                File dest = new File(dir, entry.getName());
                if (!dest.getCanonicalPath().startsWith(prefix)) throw new IOException("资源路径无效");
                if (entry.isDirectory()) continue;
                dest.getParentFile().mkdirs();
                try (FileOutputStream out = new FileOutputStream(dest)) {
                    int n;
                    while ((n = zip.read(buf)) != -1) out.write(buf, 0, n);
                }
            }
        }
        if (!ready.createNewFile()) throw new IOException("资源安装失败");
        // Only remove old bundled resources with our completion marker.
        File[] old = app.getFilesDir().listFiles(f -> f.getName().matches(group + "-[0-9a-f]{64}")
                && !f.equals(dir) && new File(f, ".installed").isFile());
        if (old != null) for (File folder : old) removeTree(folder);
        return dir;
    }

    private static void removeTree(File f) {
        File[] children = f.listFiles();
        if (children != null) for (File child : children) removeTree(child);
        f.delete();
    }

    void sync(Context app) throws IOException {
        SharedPreferences p = app.getSharedPreferences("monitor", 0);
        String folder = p.getString("tree", "");
        boolean active = p.getBoolean("active", false);
        PyObject module = engine(app);
        module.callAttr("recording", active, !folder.isEmpty(), p.getString("file", ""));
        if (folder.isEmpty()) return;
        Uri tree = Uri.parse(folder);
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree));
        String[] columns = {"document_id", "_display_name", "_size"};
        TreeMap<String, Uri> documents = new TreeMap<>();
        Map<String, Long> sizes = new HashMap<>();
        try (Cursor cursor = app.getContentResolver().query(children, columns, null, null, null)) {
            if (cursor == null) throw new IOException("无法读取录制目录");
            while (cursor.moveToNext()) {
                String name = cursor.getString(1);
                if (name == null || !name.matches("ark-[0-9-]+\\.pcap")) continue;
                documents.put(name, DocumentsContract.buildDocumentUriUsingTree(tree, cursor.getString(0)));
                sizes.put(name, cursor.isNull(2) ? -1L : cursor.getLong(2));
            }
        }
        String error = null;
        for (Map.Entry<String, Uri> doc : documents.entrySet()) {
            String name = doc.getKey(), key = doc.getValue().toString();
            boolean live = active && name.equals(p.getString("file", ""));
            long size = sizes.get(name);
            if (!live && (size == 0 || (size >= 0 && Objects.equals(synced.get(key), size)))) continue;
            try (ParcelFileDescriptor fd = app.getContentResolver().openFileDescriptor(doc.getValue(), "r")) {
                if (fd == null) throw new IOException("无法读取录制文件");
                module.callAttr("sync_file", fd.detachFd(), live);
            } catch (IOException | RuntimeException e) {
                error = name + " · " + e.getMessage();
                continue;
            }
            synced.put(key, size);
        }
        if (error != null) throw new IOException(error);
    }
}
