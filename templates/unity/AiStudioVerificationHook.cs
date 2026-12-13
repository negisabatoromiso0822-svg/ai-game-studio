#if UNITY_EDITOR
using System;
using System.IO;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

/// <summary>
/// Optional verification hook for AI Game Studio (copy into Assets/Editor/ in your Unity project).
/// Invoked in batch mode:
///   Unity.exe -batchmode -quit -projectPath <path> -logFile <log> -executeMethod AiStudioVerificationHook.RunSmokeAndCapture
/// Note: omit -nographics when capturing screenshots.
/// </summary>
public static class AiStudioVerificationHook
{
    public static void RunSmokeAndCapture()
    {
        try
        {
            string outDir = Path.Combine(Application.dataPath, "..", ".studio", "captures");
            Directory.CreateDirectory(outDir);

            // Open the first enabled scene in Build Settings if available
            var scenes = EditorBuildSettings.scenes;
            string scenePath = "";
            foreach (var s in scenes)
            {
                if (s.enabled && File.Exists(s.path))
                {
                    scenePath = s.path;
                    break;
                }
            }

            if (!string.IsNullOrEmpty(scenePath))
            {
                EditorSceneManager.OpenScene(scenePath, OpenSceneMode.Single);
            }

            string shotPath = Path.Combine(outDir, "smoke.png");
            var cam = Camera.main != null ? Camera.main : UnityEngine.Object.FindFirstObjectByType<Camera>();
            if (cam != null)
            {
                int w = 1280, h = 720;
                var rt = new RenderTexture(w, h, 24);
                var prev = cam.targetTexture;
                cam.targetTexture = rt;
                cam.Render();
                RenderTexture.active = rt;
                var tex = new Texture2D(w, h, TextureFormat.RGB24, false);
                tex.ReadPixels(new Rect(0, 0, w, h), 0, 0);
                tex.Apply();
                cam.targetTexture = prev;
                RenderTexture.active = null;
                UnityEngine.Object.DestroyImmediate(rt);
                File.WriteAllBytes(shotPath, tex.EncodeToPNG());
                UnityEngine.Object.DestroyImmediate(tex);
            }

            string statusPath = Path.Combine(outDir, "smoke_status.json");
            string json = $"{{\"ok\":true,\"scene\":\"{scenePath.Replace("\\", "/")}\",\"screenshot\":\"{shotPath.Replace("\\", "/")}\"}}";
            File.WriteAllText(statusPath, json);
            Debug.Log("[AiStudioVerificationHook] Smoke capture succeeded: " + statusPath);
            EditorApplication.Exit(0);
        }
        catch (Exception ex)
        {
            Debug.LogError("[AiStudioVerificationHook] Failed: " + ex);
            EditorApplication.Exit(1);
        }
    }
}
#endif
