{
  lib,
  python3Packages,
  tzdata,
}:

python3Packages.buildPythonApplication {
  pname = "ai-agent-metrics";
  version = "0.1.0";
  pyproject = true;

  src = ./.;

  build-system = with python3Packages; [
    setuptools
  ];

  dependencies = with python3Packages; [
    pyyaml
  ];

  nativeCheckInputs = [
    tzdata
  ];

  env.AI_METRICS_REPO_RATES = "${../../hosts/atelier/rates.yaml}";

  preCheck = ''
    export TZDIR="${tzdata}/share/zoneinfo"
  '';

  checkPhase = ''
    runHook preCheck
    python3 -m unittest discover -s tests -v
    $out/bin/ai-agent-metrics-collector --help >/dev/null
    runHook postCheck
  '';

  pythonImportsCheck = [
    "ai_agent_metrics"
  ];

  meta = {
    description = "AI Agent usage metrics collector for VictoriaMetrics";
    license = lib.licenses.mit;
    mainProgram = "ai-agent-metrics-collector";
  };
}
