package app.kitchen.phone;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Talks to the Kitchen program on your computer. Blocking: call from a background thread. */
final class Api {
    static final class Unauthorized extends IOException {
        Unauthorized() { super("Not paired any more"); }
    }

    private Api() {}

    static String clean(String url) {
        String u = url == null ? "" : url.trim();
        if (u.isEmpty()) return u;
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    private static JSONObject call(String base, String path, String token, JSONObject body, int readSeconds) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(clean(base) + path).openConnection();
        try {
            c.setConnectTimeout(8000);
            c.setReadTimeout(readSeconds * 1000);
            c.setRequestProperty("Accept", "application/json");
            if (token != null && !token.isEmpty()) c.setRequestProperty("Authorization", "Bearer " + token);
            if (body != null) {
                byte[] b = body.toString().getBytes(StandardCharsets.UTF_8);
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.setFixedLengthStreamingMode(b.length);
                try (OutputStream o = c.getOutputStream()) { o.write(b); }
            }
            int code = c.getResponseCode();
            if (code == 401) throw new Unauthorized();
            InputStream in = code >= 400 ? c.getErrorStream() : c.getInputStream();
            String text = in == null ? "{}" : read(in);
            try {
                JSONObject j = new JSONObject(text);
                if (code >= 400 && !j.has("ok")) j.put("ok", false);
                return j;
            } catch (JSONException e) {
                throw new IOException("The computer sent something unexpected.");
            }
        } finally {
            c.disconnect();
        }
    }

    private static String read(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = in.read(buf)) > 0 && out.size() < 1_000_000) out.write(buf, 0, n);
        return out.toString("UTF-8");
    }

    static JSONObject pair(String url, String code, String deviceName) throws IOException, JSONException {
        return call(url, "/v1/pair", null, new JSONObject().put("code", code).put("name", deviceName), 15);
    }

    static JSONObject ping(Store s) throws IOException {
        return call(s.url(), "/v1/ping", s.token(), null, 10);
    }

    /** Waits up to waitSeconds for something new. */
    static JSONObject messages(Store s, long since, int waitSeconds) throws IOException {
        return call(s.url(), "/v1/messages?since=" + since + "&wait=" + waitSeconds, s.token(), null, waitSeconds + 10);
    }

    static JSONObject act(Store s, long id, String action, String pin) throws IOException, JSONException {
        JSONObject b = new JSONObject().put("id", id).put("action", action);
        if (pin != null && !pin.isEmpty()) b.put("pin", pin);
        return call(s.url(), "/v1/act", s.token(), b, 15);
    }
}
