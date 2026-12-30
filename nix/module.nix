# The same module for NixOS and Home Manager; they only differ in where packages go.
packagesPath:
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.twenty-useless-apps;
in
{
  options.programs.twenty-useless-apps = {
    enable = lib.mkEnableOption "20 Useless Apps, an iPhone game, in a small Android machine. The game itself is installed afterwards, with `twenty-useless-apps install`";

    gameFolder = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "$HOME/Games/TwentyUselessApps";
      description = "The folder the game and its progress are kept in. null means ~/.local/share/twenty-useless-apps.";
    };

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ../package.nix { inherit (cfg) gameFolder; };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { inherit (config.programs.twenty-useless-apps) gameFolder; }";
      description = "The package with the launcher, the app menu entry and the icon.";
    };
  };

  config = lib.mkIf cfg.enable (lib.setAttrByPath packagesPath [ cfg.package ]);
}
