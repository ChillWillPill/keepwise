package app.keepwise.money;

import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.google.android.play.core.review.ReviewInfo;
import com.google.android.play.core.review.ReviewManager;
import com.google.android.play.core.review.ReviewManagerFactory;

// Google Play's own rating sheet, shown inside the app. Google decides whether it actually appears.
@CapacitorPlugin(name = "ReviewBridge")
public class ReviewBridge extends Plugin {
    @PluginMethod
    public void ask(PluginCall call) {
        try {
            ReviewManager m = ReviewManagerFactory.create(getContext());
            m.requestReviewFlow().addOnCompleteListener(t -> {
                if (!t.isSuccessful()) { call.reject("unavailable"); return; }
                ReviewInfo info = t.getResult();
                m.launchReviewFlow(getActivity(), info).addOnCompleteListener(x -> call.resolve());
            });
        } catch (Exception e) { call.reject("unavailable"); }
    }
}
