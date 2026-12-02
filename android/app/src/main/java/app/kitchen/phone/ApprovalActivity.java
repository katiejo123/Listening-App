package app.kitchen.phone;

import android.app.Activity;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

/** Where you type your PIN to approve something like unlocking the front door. */
public class ApprovalActivity extends Activity {
    private long id;
    private EditText pin;
    private TextView out;
    private Button go;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE);
        id = getIntent().getLongExtra("id", -1);
        JSONObject m = new Store(this).find(id);
        int pad = (int) (24 * getResources().getDisplayMetrics().density);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad * 2, pad, pad);

        TextView title = new TextView(this);
        title.setTextSize(24);
        title.setText(m == null ? "Approve with your PIN" : m.optString("title"));
        TextView body = new TextView(this);
        body.setTextSize(16);
        body.setPadding(0, pad / 2, 0, pad / 2);
        body.setText(m == null ? "This request may have expired." : m.optString("body"));

        pin = new EditText(this);
        pin.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        pin.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        pin.setTextSize(28);
        pin.setGravity(Gravity.CENTER);
        pin.setHint("PIN");
        pin.setContentDescription("PIN");

        go = new Button(this);
        go.setText("Approve");
        go.setOnClickListener(v -> send("approve", pin.getText().toString()));
        Button no = new Button(this);
        no.setText("It wasn't me");
        no.setOnClickListener(v -> send("deny", null));
        out = new TextView(this);
        out.setTextSize(16);
        out.setPadding(0, pad / 2, 0, 0);
        out.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);

        root.addView(title);
        root.addView(body);
        root.addView(pin);
        root.addView(go);
        root.addView(no);
        root.addView(out);
        setContentView(root);
        pin.requestFocus();
    }

    private void send(String action, String pinText) {
        go.setEnabled(false);
        final Store s = new Store(this);
        new Thread(() -> {
            String msg;
            boolean ok = false;
            boolean closed = false;
            try {
                JSONObject r = Api.act(s, id, action, pinText);
                ok = r.optBoolean("ok");
                msg = r.optString("message", ok ? "Done." : "That didn't work.");
                closed = ok || "deny".equals(action) || msg.contains("expired") || msg.contains("no longer") || msg.contains("locked") || msg.contains("Too many");
            } catch (Exception e) {
                msg = "Couldn't reach your computer. Nothing was done.";
            }
            final String shown = msg;
            final boolean done = closed;
            final boolean good = ok;
            runOnUiThread(() -> {
                pin.setText("");
                out.setText(shown);
                if (done) {
                    Notifs.cancel(this, id);
                    pin.setEnabled(false);
                    if (good) out.postDelayed(this::finish, 1500);
                } else {
                    go.setEnabled(true);
                    pin.requestFocus();
                }
            });
        }).start();
    }
}
