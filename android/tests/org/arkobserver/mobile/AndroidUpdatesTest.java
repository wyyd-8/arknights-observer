package org.arkobserver.mobile;

import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Test;
import static org.junit.Assert.*;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;

public class AndroidUpdatesTest {
    private static final String HASH = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

    private JSONObject release(String version) throws Exception {
        String file = "ark-observer-android.apk";
        JSONObject asset = new JSONObject().put("name", file).put("digest", "sha256:"+HASH)
                .put("size", 3).put("browser_download_url", "https://github.com/"+BuildConfig.RELEASE_REPOSITORY
                        +"/releases/download/v"+version+"/"+file);
        return new JSONObject().put("tag_name", "v"+version).put("prerelease", false).put("draft", false)
                .put("assets", new JSONArray().put(asset));
    }

    @Test public void stableUpgradeOnly() throws Exception {
        assertTrue(AndroidUpdates.compareVersions("1.10.0", "1.9.9") > 0);
        assertNull(AndroidUpdates.parse(release(BuildConfig.VERSION_NAME)));
        assertNull(AndroidUpdates.parse(release("99.0.0").put("draft", true)));
        assertNull(AndroidUpdates.parse(release("99.0.0").put("prerelease", true)));
        assertNull(AndroidUpdates.parse(release("99.0.0").put("assets",new JSONArray())));
        assertEquals("99.0.0", AndroidUpdates.parse(release("99.0.0")).version);
    }

    @Test public void requireReleaseUrlAndDigest() throws Exception {
        for (String field : new String[]{"browser_download_url","digest"}) {
            JSONObject row = release("99.0.0");
            row.getJSONArray("assets").getJSONObject(0).put(field, "");
            assertThrows(IOException.class, () -> AndroidUpdates.parse(row));
        }
    }

    @Test public void acceptOnlyExactApkBytes() throws Exception {
        AndroidUpdates.Release next = AndroidUpdates.parse(release("99.0.0"));
        byte[] data = {97,98,99};
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        AndroidUpdates.copyVerified(new ByteArrayInputStream(data), out, next);
        assertArrayEquals(data, out.toByteArray());
        for (byte[] bytes : new byte[][]{{97,98},{97,98,0},{97,98,99,0}}) {
            assertThrows(IOException.class, () -> AndroidUpdates.copyVerified(new ByteArrayInputStream(bytes), null, next));
        }
    }
}
