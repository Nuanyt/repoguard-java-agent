package com.repoguard.intellij;

import com.intellij.openapi.actionSystem.AnAction;
import com.intellij.openapi.actionSystem.AnActionEvent;
import com.intellij.openapi.project.Project;

/** Shows connection status and disk-only fallback notice. */
public final class RepoGuardStatusAction extends AnAction {
    @Override
    public void actionPerformed(AnActionEvent event) {
        Project project = event.getProject();
        if (project == null) {
            return;
        }
        RepoGuardService service = project.getService(RepoGuardService.class);
        service.notifyUser(service.statusSummary());
    }
}
