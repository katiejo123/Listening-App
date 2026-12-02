package app.kitchen.phone;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.format.DateUtils;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

/** Pair this phone with your computer, then check that it's connected. Everything else happens in notifications. */
public class MainActivity extends Activity {
    private LinearLayout root;
    private Store store;
    private int pad;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        store = new Store(this);
        pad = (int) (20 * getResources().getDisplayMetrics().density);
        ScrollView sv = new ScrollView(this);
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad * 2, pad, pad);
        sv.addView(root);
        setContentView(sv);
        if (Build.VERSION.SDK_INT >= 33) requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
    }

    @Override
    protected void onResume() {
        super.onResume();
        draw();
        if (store.paired()) {
            try {
                ListenService.start(this);
            } catch (RuntimeException ignored) {
            }
        }
    }

    private TextView text(String s, int size, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(size);
        t.setPadding(0, pad / 3, 0, pad / 3);
        if (bold) t.setTypeface(t.getTypeface(), android.graphics.Typeface.BOLD);
        return t;
    }

    private Button button(String label, View.OnClickListener l) {
        Button x = new Button(this);
        x.setText(label);
        x.setAllCaps(false);
        x.setOnClickListener(l);
        return x;
    }

    private void draw() {
        root.removeAllViews();
        root.addView(text(store.paired() && !store.household().isEmpty() ? store.household() : "Kitchen", 26, true));
        if (!store.paired()) drawPairing();
        else drawPaired();
    }

    private void drawPairing() {
        root.addView(text("Connect to your kitchen computer", 18, false));
        root.addView(text("On the computer, open the dashboard, go to Phone, and make a pairing code. Then type the address it shows here along with the code.", 15, false));
        final EditText url = new EditText(this);
        url.setHint("Address, like http://100.101.102.103:8767");
        url.setInputType(android.text.InputType.TYPE_TEXT_VARIATION_URI);
        url.setSingleLine(true);
        final EditText code = new EditText(this);
        code.setHint("Pairing code, like K7QM-4XD2");
        code.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS | android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        code.setSingleLine(true);
        final TextView out = text("", 15, false);
        out.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        final Button go = button("Pair this phone", null);
        go.setOnClickListener(v -> {
            go.setEnabled(false);
            out.setText("Connecting…");
            final String u = Api.clean(url.getText().toString());
            final String c = code.getText().toString();
            new Thread(() -> {
                String msg = null;
                try {
                    JSONObject r = Api.pair(u, c, Build.MODEL == null ? "Phone" : Build.MODEL);
                    if (r.optBoolean("ok")) {
                        store.pair(u, r.getString("token"), r.optString("person"), r.optString("household"), r.optLong("since"));
                    } else {
                        msg = r.optString("message", "That didn't work.");
                    }
                } catch (Exception e) {
                    msg = "Couldn't reach " + u + ". Check the address, and that Tailscale is on if you're away from home.";
                }
                final String shown = msg;
                runOnUiThread(() -> {
                    if (shown == null) {
                        draw();
                        ListenService.start(this);
                    } else {
                        out.setText(shown);
                        go.setEnabled(true);
                    }
                });
            }).start();
        });
        root.addView(url);
        root.addView(code);
        root.addView(go);
        root.addView(out);
    }

    private void drawPaired() {
        root.addView(text("Paired" + (store.person().isEmpty() ? "" : " as " + store.person()), 18, false));
        final TextView st = text("Checking the connection…", 15, false);
        st.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        root.addView(st);
        new Thread(() -> {
            String s;
            try {
                Api.ping(store);
                s = "Connected to " + store.url();
            } catch (Api.Unauthorized e) {
                store.unpair();
                runOnUiThread(this::draw);
                return;
            } catch (Exception e) {
                s = "Can't reach " + store.url() + " right now. Is the computer on, and Tailscale connected?";
            }
            final String shown = s;
            runOnUiThread(() -> st.setText(shown));
        }).start();

        PowerManager pm = getSystemService(PowerManager.class);
        if (!pm.isIgnoringBatteryOptimizations(getPackageName())) {
            root.addView(text("Android may put the app to sleep and delay messages. Allow it to run in the background so suggestions arrive right away.", 15, false));
            root.addView(button("Allow background running", v -> startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + getPackageName())))));
        }
        root.addView(button("Notification settings", v -> startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()))));
        root.addView(button("Unpair this phone", v -> {
            ListenService.stop(this);
            store.unpair();
            draw();
        }));

        root.addView(text("Recent messages", 18, true));
        JSONArray h = store.history();
        if (h.length() == 0) root.addView(text("Nothing yet.", 15, false));
        for (int i = 0; i < h.length(); i++) {
            JSONObject m = h.optJSONObject(i);
            if (m == null) continue;
            root.addView(text(m.optString("title"), 16, true));
            root.addView(text(m.optString("body") + "\n" + DateUtils.getRelativeTimeSpanString((long) (m.optDouble("ts") * 1000)), 14, false));
        }
    }
}
