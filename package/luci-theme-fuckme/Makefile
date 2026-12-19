#
# Copyright (C) 2008-2019 Jerrykuku
#
# This is free software, licensed under the Apache License, Version 2.0 .
# Changed from luci-theme-argon for luci-theme-fuckme.
#

include $(TOPDIR)/rules.mk

LUCI_TITLE:=fuckme theme for LuCI, based on Argon
LUCI_DEPENDS:=+wget-any +jsonfilter +ucode-mod-math
LUCI_BASENAME:=fuckme-config

PKG_VERSION:=1.0.0
PKG_RELEASE:=1
PKG_PO_VERSION:=$(PKG_VERSION)-r$(PKG_RELEASE)
PKG_LICENSE:=Apache-2.0 MIT

LUCI_MINIFY_CSS:=0
LUCI_MINIFY_UT:=0

define Package/luci-theme-fuckme/conffiles
/etc/config/fuckme
/www/luci-static/fuckme/background/
endef

include $(TOPDIR)/feeds/luci/luci.mk

# call BuildPackage - OpenWrt buildroot signature
