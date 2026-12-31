{
  lib,
  stdenvNoCC,
  makeWrapper,
  closureInfo,
  bubblewrap,
  cacert,
  glibc,
  nodejs-slim_24,
  w3m,
}:

let
  node = nodejs-slim_24;
  scripts = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.fileFilter (f: f.hasExt "ts") ./.;
  };
  # 箱の中に見せる Nix ストアのパス。ストア全体は見せない。
  inside = closureInfo {
    rootPaths = [
      node
      w3m
      glibc
      cacert
      scripts
    ];
  };
in
stdenvNoCC.mkDerivation {
  pname = "agent-runner";
  version = "0.1.0";
  src = scripts;
  dontUnpack = true;

  nativeBuildInputs = [ makeWrapper ];

  doCheck = true;
  checkPhase = ''
    runHook preCheck
    ${lib.getExe node} --test ${scripts}/test.ts
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    makeWrapper ${lib.getExe node} $out/bin/agent-runner \
      --add-flags ${scripts}/server.ts \
      --set BWRAP ${lib.getExe bubblewrap} \
      --set W3M ${lib.getExe w3m} \
      --set GLIBC ${glibc} \
      --set CA_BUNDLE ${cacert}/etc/ssl/certs/ca-bundle.crt \
      --set STORE_PATHS ${inside}/store-paths
    runHook postInstall
  '';

  meta.mainProgram = "agent-runner";
}
