package app.kitchen.phone;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Everything the app remembers: where the computer is, the pairing token, and recent messages. */
final class Store {
    private static final int KEEP = 50;
    private final SharedPreferences p;

    Store(Context c) {
        p = c.getApplicationContext().getSharedPreferences("kitchen", Context.MODE_PRIVATE);
    }

    boolean paired() { return !token().isEmpty(); }
    String url() { return p.getString("url", ""); }
    String token() { return p.getString("token", ""); }
    String person() { return p.getString("person", ""); }
    String household() { return p.getString("household", ""); }
    long since() { return p.getLong("since", 0); }
    long lastOk() { return p.getLong("last_ok", 0); }

    void pair(String url, String token, String person, String household, long since) {
        p.edit().putString("url", url).putString("token", token).putString("person", person)
                .putString("household", household).putLong("since", since).putString("history", "[]").apply();
    }

    void unpair() { p.edit().clear().apply(); }
    void setSince(long id) { p.edit().putLong("since", id).apply(); }
    void markOk() { p.edit().putLong("last_ok", System.currentTimeMillis()).apply(); }

    synchronized void remember(JSONObject m) {
        try {
            JSONArray old = new JSONArray(p.getString("history", "[]"));
            JSONArray fresh = new JSONArray();
            fresh.put(m);
            for (int i = 0; i < old.length() && fresh.length() < KEEP; i++) {
                if (old.getJSONObject(i).optLong("id") != m.optLong("id")) fresh.put(old.get(i));
            }
            p.edit().putString("history", fresh.toString()).apply();
        } catch (JSONException ignored) {
        }
    }

    synchronized JSONArray history() {
        try {
            return new JSONArray(p.getString("history", "[]"));
        } catch (JSONException e) {
            return new JSONArray();
        }
    }

    JSONObject find(long id) {
        JSONArray h = history();
        for (int i = 0; i < h.length(); i++) {
            JSONObject m = h.optJSONObject(i);
            if (m != null && m.optLong("id") == id) return m;
        }
        return null;
    }
}
